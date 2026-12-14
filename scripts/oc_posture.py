#!/usr/bin/env python3
"""oc.sh posture: the allocator's one reading. Measured burn and labelled estimates against each pool's line.

    oc.sh posture                              # family table, login proposals, per-program spend, drift
    oc.sh posture --json                       # the same, for the allocator agent and the forklift
    oc.sh posture --at 2026-11-18T05:00:19Z    # replay a past moment: nothing after it is read
    oc.sh posture --queue-file PATH            # a saved normalized queue as JSON (tests, replays; - for stdin)

Per subscription family (the posture design A4 [ap:XGR7BU] §4): each login's used %, its line to the
95% aim, its 1 h and 6 h burn (never across a reset); the family's line (Claude's less Dan's buffer of
10 points a day), a planned spike's lowered line, the ratio and the band: cold < 0.7 · on line 0.7–1.3
· hot > 1.3 · wall. Per program: six-hour spend by family and by role group (contract W1), `landed`
beside a group with no call in 15 minutes. Logins: A4 §5d's sort, as a proposal. Drift between the
committed queue in engine.sqlite3 and what the machines see. No account or allocator policy is changed; a
live first spend durably marks its spike started, and the local Neon reader may update its scalar-only file cache.

Points are percent points of one login's meter. A program's points are the meter's measured burn
shared out by the program's API-dollar share of that family's calls in the same six hours.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from allocator_providers import call_families, is_model_scoped_window, meter_families, peak_families, primary_windows, window_period_hours  # noqa: E402
import usage_db_quota as quota  # noqa: E402
from oc_subscriptions import read_all as subscription_readings  # noqa: E402
from oc_backend import native_quick_workers  # noqa: E402
from engine.meta.rules import program_of_row  # noqa: E402  (one rule for a ledger row's program, spec VXED27 §5 M10)
from engine.meta import rules as meta_rules  # noqa: E402  (one table for a codebook row's role group, §5 role)
from oc_common import cap_line  # noqa: E402

QUEUE_PAGE = "[ap:153CP4]"
DEFAULT_PROGRAM_LIMIT = 15       # top burning programs kept beside active and held ones in text output
AIM = 95.0
BUFFER_POINTS_A_DAY = 10.0       # claude_reserve_points_a_day on the ladders page [ap:UM3CSW]
NEXT_WAKE_MINUTES = 50.0
SPEND_WINDOW = 6 * 3600          # six-hour spend
LANDED_AFTER = 15 * 60           # a role group with no call in 15 minutes has landed (W1)
STALE_AFTER = 15 * 60            # older meter readings are unknown, never room or a band
QUIET_DRIFT = 24 * 3600          # a listed program with no calls for a day and no hold is drift
SPIKE_EARLY = 2 * 3600           # a `for` program spending after `from` minus two hours starts the spike
COLD_BELOW, HOT_OVER = 0.7, 1.3
WALL_MARGIN = 3.0                # every login within 3 points of its switch line: wall
REFILL_WITHIN_H = 3.0            # a login this close to its reset counts as refilled
BANDS = ("cold", "on line", "hot", "wall")
GROUPS = ("conductor", "authors", "auditors", "doing", "other")
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state")) / "opencode-companion"


# ----------------------------------------------------------------------------- small readers

def iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hm(ts: float | None) -> str:
    return "—" if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%m-%d %H:%M")


def parse_moment(value) -> float | None:
    """An ISO moment or the status page's `2026-11-19 14:00 UTC`, as UTC epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        text = re.sub(r"\s*UTC$", "", text).replace(" ", "T")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _rows(conn: sqlite3.Connection, sql: str, args=()) -> list[dict]:
    cursor = conn.execute(sql, args)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def r1(value):
    return None if value is None else round(float(value), 1)


def r2(value):
    return None if value is None else round(float(value), 2)


# ----------------------------------------------------------------------------- the typed queue

def _alloc_items(answer) -> list[dict]:
    """One Room answer's rows, or nothing when the read itself is in doubt (the caller names the warning)."""
    if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
        return []
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    items = data.get("items") or answer.get("items") or []
    return [row for row in items if isinstance(row, dict)]


def _answer_error(answer) -> str | None:
    """The one line a failed Room answer carries, for a warning that never becomes an error."""
    if not isinstance(answer, dict):
        return "no answer"
    error = answer.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "") or None
    return str(error) if error else None


def _release_text(hold: dict | None) -> str | None:
    """A typed hold's one-line release reading: resume · dan · sealed <blockers> · at <ISO>."""
    if not hold:
        return None
    kind = hold.get("release_kind") or "resume"
    if kind == "manual":
        return "dan"
    if kind == "sealed":
        return " ".join(["sealed", *(str(b) for b in hold.get("blockers") or ())])
    if kind == "at":
        return f"at {iso(hold.get('release_at'))}"
    return str(kind)


# @beacon[
#   id=oc-posture@read_queue_from_room,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Reads the committed allocator queue, its active holds and its spikes from one Room.open() reader (engine.sqlite3 behind Store.reader, never a Workflowy page), normalizes every typed row into the entry and spike shapes the posture joins use (program, queue_key, words, class, care, note, unlined, held, hold, held_at, release_kind, owner_kind, release_at, blockers, release text; spike_id, version, label, starts_at, from, release_by, pace, state, first_spend_at, programs, for, families, on), and returns (queue, source, why not) with an unreadable or unadmitted store reported as one warning rather than an error.,
# ]
def read_queue_from_room() -> tuple[dict | None, str, str | None]:
    """The committed queue from `engine.sqlite3` behind Room; (queue, source, why it could not be read)."""
    source = "engine.sqlite3"
    try:
        from engine.room import Room
        room = Room.open()
    except Exception as exc:  # noqa: BLE001 - an absent or unreadable store is one warning, never fatal
        return None, source, f"allocator queue unreadable: {' '.join(str(exc).split())[:200]}"
    try:
        queue = room.allocator_queue()
        holds = room.allocator_holds(active_only=True)
        spikes = room.allocator_spikes(active_only=False)
    except Exception as exc:  # noqa: BLE001 - the posture reading continues without an overlay
        return None, source, f"allocator queue unreadable: {' '.join(str(exc).split())[:200]}"
    finally:
        try:
            room.store.close()
        except Exception:  # noqa: BLE001 - a reader that is already gone closes nothing
            pass
    for answer in (queue, holds, spikes):
        if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
            return None, source, (f"allocator queue unreadable: {_answer_error(answer)}"
                                  if _answer_error(answer) else "allocator queue unreadable: unknown coverage")
    active = {row.get("program") or row.get("queue_key"): row for row in _alloc_items(holds)}
    entries = []
    for rank, row in enumerate(_alloc_items(queue), start=1):
        hold = active.get(row.get("program")) or active.get(row.get("queue_key")) or None
        blockers = [str(b) for b in (hold or {}).get("blockers") or ()]
        entries.append({**row, "rank": rank,
                        "program": row.get("program") or row.get("queue_key"),
                        "queue_key": row.get("queue_key"),
                        "words": str(row.get("words") or ""),
                        "class": row.get("class") or "important",
                        "care": row.get("care") or "flexible",
                        "note": row.get("note"),
                        "unlined": bool(row.get("unlined")),
                        "held": hold is not None,
                        "hold": (hold or {}).get("reason_text"),
                        "held_at": (hold or {}).get("held_at"),
                        "release_kind": (hold or {}).get("release_kind"),
                        "owner_kind": (hold or {}).get("owner_kind"),
                        "release_at": (hold or {}).get("release_at"),
                        "blockers": blockers,
                        "blocker_programs": blockers,
                        "release": _release_text(hold)})
    spike_rows = [{**row, "for": list(row.get("programs") or ()),
                   "from": iso(row.get("starts_at")), "why": row.get("note"),
                   "on": list(row.get("families") or ())} for row in _alloc_items(spikes)]
    return {"entries": entries, "spikes": spike_rows, "warnings": []}, source, None


def _queue_from_json(path: str) -> tuple[dict | None, str, str | None]:
    """A saved normalized queue for a replay or a test: JSON only, never the retired page grammar."""
    from oc_common import read_text_source
    try:
        text = read_text_source(path, strip=False, allow_empty=True)
    except (OSError, UnicodeError, SystemExit) as exc:
        return None, path, f"status page unreadable: {' '.join(str(exc).split())[:200]}"
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, path, f"status page is not JSON: {' '.join(str(exc).split())[:200]}"
    if not isinstance(data, dict):
        return None, path, "status page is not a JSON object"
    entries = data.get("entries") if isinstance(data.get("entries"), list) else []
    spikes = data.get("spikes") if isinstance(data.get("spikes"), list) else []
    return ({"entries": [row for row in entries if isinstance(row, dict)],
             "spikes": [row for row in spikes if isinstance(row, dict)],
             "warnings": [str(w) for w in data.get("warnings") or ()]}, path, None)

# ----------------------------------------------------------------------------- spikes

# @beacon[
#   id=oc-posture@spike_state,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One planned spike's state at the moment (A4 §6) from its typed times: started once a `for` program spends (durably recorded), expired at release_by with no such spend, late past starts_at, pending before it. Pending and late hold the lowered line, and both typed epoch seconds and the retired page text are read.,
# ]
def spike_state(spike: dict, now: float, first_spend: float | None) -> str:
    """pending · late · started · expired, from the spike's times and its programs' first spend after
    `from` minus two hours (``first_spend``: None when none of them has spent since)."""
    start = spike.get("starts_at") if spike.get("starts_at") is not None else parse_moment(spike.get("from"))
    release = spike.get("release_by")
    if not isinstance(release, (int, float)) or isinstance(release, bool):
        release = parse_moment(release)
    if first_spend is not None:
        return "started"
    if release is not None and now >= release:
        return "expired"
    if start is not None and now >= start:
        return "late"
    return "pending"


# @beacon[
#   id=oc-posture@spike_factor,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The share of a login's line a spike in force leaves for now: its pace when the login's family is covered (its typed families, an empty set meaning every family) and its reset falls after its typed starts_at; 1 (the full line) when it resets before the start, since that room expires anyway.,
# ]
def spike_factor(family: str, resets_at: float | None, spikes: list[dict]) -> float:
    """The lowest `pace` among spikes in force that cover this login, else 1.0."""
    factor = 1.0
    for spike in spikes:
        if spike.get("state") not in ("pending", "late"):
            continue
        covered = spike.get("families") if "families" in spike else spike.get("on")
        if covered and family not in [str(f).strip().lower() for f in covered]:
            continue
        start = spike.get("starts_at") if spike.get("starts_at") is not None else parse_moment(spike.get("from"))
        if start is None or resets_at is None or resets_at <= start:
            continue
        try:
            factor = min(factor, max(0.0, float(spike.get("pace"))))
        except (TypeError, ValueError):
            continue
    return factor


# ----------------------------------------------------------------------------- role groups (W1)

# @beacon[
#   id=oc-posture@role_group,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=W1's role group for one session, by Meta's one reading and table (spec VXED27 §5 role): its codebook row (the launch stamp's, else the taxonomy's read row: session_rows.row_code), else the one derived reading of a session with none (engine.meta.rules.role_reading: the ledger's seat_role as a row, title or agent words only where the ledger holds neither), through ROLE_GROUPS (AUDIT_* auditors · IMPL doing · PROMPT_AUTHOR, PREPASS and SPEC_AUTHOR authors · CONDUCTOR · MANAGER · any other row other).,
# ]
def role_group(row_code, seat_role, agent=None, title=None) -> str:
    """conductor · authors · auditors · doing · other (contract W1, with the pre-pass's correction 2), or manager for a
    Manager: the session's row, else Meta's derived reading of it (``rules.role_reading``), by Meta's one table
    (``rules.role_group``)."""
    return meta_rules.role_group(meta_rules.role_reading(row_code, seat_role, title=title, agent=agent)[0])


# @beacon[
#   id=oc-posture@outside_lane,
#   slice_labels=opc-allocator-agent,opc-data-map,
#   kind=ast,
#   comment=Attribute non-program spend from birth-stamped accounting_owner (or lane:<owner> root) with display names from config/standing_roles.toml and compatibility Manager/fork labels, keeping pre-cutover job:manager-label rows unchanged.,
# ]
def outside_lane(root, accounting_owner=None) -> str:
    from usage_db_sources import birth_lane_owner, lane_display_name

    text = str(root or "")
    if text.startswith("manager:"):
        return "Managers"
    if text.startswith("job:manager:"):
        return "forks"
    owner = birth_lane_owner(accounting_owner)
    if owner is None and text.startswith("lane:"):
        owner = birth_lane_owner(text.removeprefix("lane:"))
    if owner:
        return lane_display_name(owner)
    if text.startswith("job:manager-label:"):
        return "Manager jobs"
    return "other"


# ----------------------------------------------------------------------------- meters

def period_hours(window) -> float | None:
    """Window period in hours via the shared quota-window normaliser."""
    return window_period_hours(window)


# @beacon[
#   id=oc-posture@login_line,
#   slice_labels=opc-allocator-agent,opc-pool-choice,
#   kind=ast,
#   comment=The points an hour that would land a login on the aim at its reset: max(aim - used, 0) / hours_left; a weekly or monthly login within three hours of its reset counts as refilled. The denominator of a window's pace ratio.,
# ]
def login_line(used, hours_left, period, aim) -> tuple[float | None, bool]:
    """Points an hour that land the login on the aim at its reset; a weekly or monthly login within
    three hours of its reset counts as refilled (A4 §4)."""
    if used is None or hours_left is None or hours_left <= 0:
        return None, False
    if period and period > 24 and hours_left < REFILL_WITHIN_H:
        return aim / (hours_left + period), True
    return max(aim - used, 0.0) / hours_left, False


def _reader_configured(provider: str) -> bool:
    """The private registry selects an enabled real meter; no OpenCode or provider read."""
    import oc_subscriptions as subs
    try:
        accounts, _ = subs._validate_file(subs.registry_path())
    except subs.RegistryError:
        return False
    return any(account.provider == provider and account.enabled for account in accounts)


def meter_point_scale(unit, limit_value) -> float:
    """Points per native meter unit: percent already is points."""
    return 100.0 / limit_value if limit_value and str(unit or "percent") != "percent" else 1.0


# @beacon[
#   id=oc-posture@read_logins,
#   slice_labels=opc-allocator-agent,opc-allocator,opc-neon-usage,opc-provider-billing,opc-usage-store,
#   kind=ast,
#   comment=Read quota windows via usage_db_quota.pace_report (falling back to a writable pace_report(str(db_path)) open on sqlite3.OperationalError whenever read_only=False, as called by build_posture), check private subscriptions.json via _reader_configured to drop shadowed ledger rows, clear readings older than STALE_AFTER (15 m), exclude sampled Neon rows, and map providers through allocator_providers.meter_families().,
# ]
def read_logins(conn, now: float, until: float | None, aim: float,
                db_path: Path | None = None, *, read_only: bool = False) -> tuple[list[dict], list[dict]]:
    """Retain source age but clear stale usage, room and burn for every meter and estimate.
    Configured Go, Open Design and Command Code use their real meters, never retained or historical ledger rows.
    Neon samples are retained history, not another capacity projection beside its normalized live batch.
    Read-only consumers need only the existing meter table."""
    from oc_usage import CLAUDE_ANNUAL_SOURCE, claude_observation_current

    try:
        rows = quota.pace_report(conn, aim=aim, now=now, until=until, **({"read_only": True} if read_only else {}))
    except sqlite3.OperationalError:
        if db_path is None or read_only:
            raise
        # A ledger missing a quota table cannot pass pace_report's schema check read-only: read it the
        # way `oc.sh usage_db pace` does, on pace_report's own connection.
        rows = quota.pace_report(str(db_path), aim=aim, now=now, until=until)
    logins, balances = [], []
    real_readers = {provider for provider in ("opendesign", "opencode-go", "commandcode") if _reader_configured(provider)}
    meters = meter_families()
    for row in rows:
        if row["provider"] == "neon":
            continue
        family = meters.get(row["provider"])
        if row["provider"] == "ledger":
            sources = (row.get("provider_data") or {}).get("opencode_providers") or []
            mapped = {meters[p] for p in sources if p in meters}
            family = next(iter(mapped)) if len(mapped) == 1 else None
            if any(provider in real_readers for provider in sources):
                continue
        if row.get("kind") == "balance":
            pace = (row.get("pace") or {}).get("burn_per_day") or {}
            balances.append({"provider": row["provider"], "account": row["account"], "window": row["window"],
                             "remaining_usd": r2(row.get("remaining")),
                             "usd_a_day_1d": r2((pace.get("d1") or {}).get("rate")),
                             "usd_a_day_7d": r2((pace.get("d7") or {}).get("rate"))})
            continue
        if family is None or is_model_scoped_window(row):
            continue
        limit = _rows(conn, "SELECT limit_value, unit FROM quota_readings WHERE provider=? AND account=? "
                            "AND window=? AND observed_at<=? ORDER BY observed_at DESC LIMIT 1",
                      (row["provider"], row["account"], row["window"], now))
        limit_value = limit[0]["limit_value"] if limit else None
        scale = meter_point_scale(row.get("unit"), limit_value)
        pace = row.get("pace") or {}
        burns = pace.get("burn_per_hour") or {}
        used = pace.get("estimated_percent_used", row.get("used_percent"))
        resets = row.get("resets_at")
        hours_left = (resets - now) / 3600.0 if resets is not None and resets > now else None
        line, refilled = login_line(used, hours_left, period_hours(row), aim)
        observed = row.get("observed_at")
        age = None if observed is None else now - observed
        h1, h6 = burns.get("h1"), burns.get("h6")
        annual = row.get("reading_source") == CLAUDE_ANNUAL_SOURCE
        stale = (age is None or age > STALE_AFTER or str(row.get("status") or "ok") != "ok"
                 or (annual and (not claude_observation_current(observed, now) or hours_left is None)))
        if stale:
            used, line, refilled, h1, h6 = None, None, False, None, None
        logins.append({
            "family": family, "provider": row["provider"], "account": row["account"], "window": row["window"],
            "used": used, "resets_at": resets, "hours_left": hours_left, "line": line, "refilled": refilled,
            "burn_h1": None if not h1 else h1["rate"] * scale, "burn_h6": None if not h6 else h6["rate"] * scale,
            "span_h6": None if not h6 else h6["measured_over_hours"],
            "state": None if stale else pace.get("state"),
            "estimated": bool(row.get("estimated") or pace.get("estimated")),
            "age_minutes": None if age is None else age / 60.0,
            "stale": stale,
            **({"reading_source": row["reading_source"], "credential_binding": row.get("credential_binding")}
               if annual else {}),
            **({"observed_at": observed} if family == "claude" else {}),
            "peak_now": bool((row.get("peak") or {}).get("now"))})
    return logins, balances


# ----------------------------------------------------------------------------- spend by program

def spend_family(provider, *, split_other=False) -> str:
    return call_families().get(provider) or (f"provider:{provider}" if split_other and provider else "other")


def primary_family_points(logins) -> dict[str, float]:
    """The six-hour burn in points on each family's primary window, summed across logins."""
    points: dict[str, float] = {}
    primaries = primary_windows()
    for login in logins:
        family = login["family"]
        if login["window"] == primaries.get(family) and login["burn_h6"] is not None:
            points[family] = points.get(family, 0.0) + max(login["burn_h6"], 0.0) * (login["span_h6"] or 6.0)
    return points


def api_point_rates(usd_by_family, family_points) -> dict[str, float | None]:
    """Posture's family conversion: primary-window points divided by API value in the same slice."""
    return {f: (family_points[f] / usd) if usd and f in family_points else None
            for f, usd in usd_by_family.items()}


# @beacon[
#   id=oc-posture@read_spend,
#   slice_labels=opc-allocator-agent,opc-boom,
#   kind=ast,
#   comment=Read a half-open call window with program ownership, birth-stamped accounting_owner from session metadata, and role evidence (read-only compatible with older ledgers). The usage boom rolls calls up in SQLite by session, provider and billing account and keeps separate price and credit totals plus the count of calls with neither.,
# ]
def read_spend(conn, start: float, end: float, *, by_session: bool = False) -> list[dict]:
    """Read calls or session rollups in [start, end), joined to the same program and role evidence."""
    calls = "calls c"
    extra = ""
    bounds = "WHERE c.timestamp>=? AND c.timestamp<?"
    if by_session:
        calls = ("(SELECT session_id, provider, billing_account, max(timestamp) AS timestamp, "
                 "sum(api_proxy_usd) AS api_proxy_usd, sum(glm_credits) AS glm_credits, count(*) AS calls, "
                 "count(CASE WHEN api_proxy_usd IS NULL AND glm_credits IS NULL THEN 1 END) AS unpriced_calls "
                 "FROM calls WHERE timestamp>=? AND timestamp<? GROUP BY session_id, provider, billing_account) c")
        extra = ", c.glm_credits, c.calls, c.unpriced_calls, s.stamp_launcher"
        bounds = "ORDER BY c.session_id, c.provider, c.billing_account"
    base = ("SELECT c.session_id, c.timestamp, c.provider, c.billing_account, c.api_proxy_usd, "
            "s.program_root, s.stamp_program, s.seat_role, s.agent, s.title, p.kind AS program_kind, "
            "p.name AS program_name, "
            "CASE WHEN json_valid(s.metadata) THEN json_extract(s.metadata, '$.accounting_owner') END "
            "AS accounting_owner, "
            f"{{code}} AS row_code{extra} FROM {calls} "
            "LEFT JOIN sessions s ON s.id=c.session_id LEFT JOIN programs p ON p.id=s.program_root {join}" + bounds)
    try:
        return _rows(conn, base.format(code="sr.row_code",
                                        join="LEFT JOIN session_rows sr ON sr.session_id=c.session_id "),
                     (start, end))
    except sqlite3.OperationalError:  # an older ledger without the view: the stamp alone
        return _rows(conn, base.format(code="s.stamp_row", join=""), (start, end))


def last_calls(conn, programs: list[str], end: float) -> dict[str, float | None]:
    found = {}
    for program in programs:
        rows = _rows(conn, "SELECT max(c.timestamp) AS last FROM calls c JOIN sessions s ON s.id=c.session_id "
                           "WHERE (s.program_root=? OR s.stamp_program=?) AND c.timestamp<?",
                     (program, program, end))
        found[program] = rows[0]["last"] if rows else None
    return found


def first_spend_after(conn, programs: list[str], start: float, end: float) -> float | None:
    if not programs:
        return None
    marks = ",".join("?" for _ in programs)
    rows = _rows(conn, f"SELECT min(c.timestamp) AS first FROM calls c JOIN sessions s ON s.id=c.session_id "
                       f"WHERE (s.program_root IN ({marks}) OR s.stamp_program IN ({marks})) "
                       f"AND c.timestamp>=? AND c.timestamp<?", (*programs, *programs, start, end))
    return rows[0]["first"] if rows else None


# @beacon[
#   id=oc-posture@selected_logins,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Read the selected Claude login from private $XDG_STATE_HOME/opencode-companion/claude-account.json (swallowing OSError/ValueError/TypeError into a usage.sqlite newest-anthropic-session fallback) and always infer the selected ChatGPT login from the newest openai row in usage.sqlite calls.,
# ]
def selected_logins(conn, end: float, replay: bool) -> dict[str, dict]:
    """Which login takes new work: Claude from its selection file (live, or a replay after the
    selection), else the newest Claude session's login; ChatGPT from the newest GPT call's login
    (one selector moves every running GPT session)."""
    chosen: dict[str, dict] = {}
    path = STATE_DIR / "claude-account.json"
    try:
        selection = json.loads(path.read_text(encoding="utf-8"))
        at = float(selection.get("selected_at") or 0)
        if selection.get("label") and (not replay or at <= end):
            chosen["claude"] = {"account": selection["label"], "since": iso(at) if at else None,
                                "source": "the Claude selection file"}
    except (OSError, ValueError, TypeError):
        pass
    if "claude" not in chosen:
        rows = _rows(conn, "SELECT c.billing_account AS account FROM calls c JOIN sessions s ON s.id=c.session_id "
                           "WHERE c.provider='anthropic' AND c.billing_account IS NOT NULL AND c.timestamp<? "
                           "ORDER BY s.first_call DESC LIMIT 1", (end,))
        if rows:
            chosen["claude"] = {"account": rows[0]["account"], "since": None, "source": "the newest Claude session"}
    rows = _rows(conn, "SELECT billing_account AS account, timestamp FROM calls WHERE provider='openai' "
                       "AND billing_account IS NOT NULL AND timestamp<? ORDER BY timestamp DESC LIMIT 1", (end,))
    if rows:
        chosen["chatgpt"] = {"account": rows[0]["account"], "since": None, "source": "the newest GPT call"}
    return chosen


def read_seals(now: float) -> set[str]:
    """The sealed programs at ``now``, from the engine store's seal records.

    Each record keeps its append-only ``history``, so a replay (``oc.sh posture --at``) reads the last transition at or
    before ``now``: a reopen there means the program was not sealed then. A record without history falls back to its
    own ``at``/``sealed_at``. An unmigrated or unreadable store raises (``ProgNotMigrated``, ``StoreError``,
    ``OSError``) and is never an empty set."""
    import oc_seal_ledger
    sealed = set()
    for core, entry in oc_seal_ledger.latest().items():
        history = entry.get("history")
        if isinstance(history, list) and history:
            moment = None
            for item in history:
                if not isinstance(item, dict):
                    continue
                try:
                    at = float(item.get("at", item.get("sealed_at")) or 0) / 1000.0
                except (TypeError, ValueError):
                    continue
                if at <= float(now):
                    moment = item
            if moment is not None and moment.get("state") != "reopened":
                sealed.add(f"[ap:{core}]")
            continue
        try:
            at = float(entry.get("at", entry.get("sealed_at")) or 0) / 1000.0
        except (TypeError, ValueError):
            continue
        if at <= float(now) and entry.get("state") != "reopened":
            sealed.add(f"[ap:{core}]")
    return sealed


# @beacon[
#   id=oc-posture@read_view,
#   slice_labels=opc-allocator-agent,opc-room-api,
#   kind=ast,
#   comment=Read Room programs and running session pages for current execution and pause truth; starting recovering and owned waits count while resident done recent spend and native process presence do not. Preserve partial coverage concrete observations and unknown turn_live; quota policy remains untouched.,
# ]
def read_view() -> tuple[dict[str, dict], str | None]:
    """Project Room's execution bundle without interpreting process residency or spend as work."""
    from engine.room import Room
    from program_cards import surface_group
    try:
        room, states, notes, cursor = Room.open(), {}, [], None
        active = set()
        while True:
            page = room.sessions(running=True, limit=200, cursor=cursor)
            if page.get("error"):
                notes.append(page["error"]["message"])
            active.update(s["id"] for s in page.get("items") or ())
            if not page.get("has_more"):
                break
            cursor = page["next_cursor"]
        cursor = None
        while True:
            page = room.programs(include_sealed=True, limit=200, cursor=cursor)
            notes.extend(page.get("stale") or ())
            if page.get("error"):
                notes.append(page["error"]["message"])
            for row in page.get("items") or ():
                busy = [sid for sid in row.get("active_sessions") or () if sid in active]
                states[row["program"]] = {"group": surface_group(row), "reason": row["status"],
                    "in_flight": len(busy), "busy_sessions": busy, "turn_live": row.get("turn_live"),
                    "quiet_since": row.get("quiet_since"), "paused": row.get("paused"),
                    "sealed": row["status"] == "sealed", "kind": row.get("kind"), "words": row.get("name")}
            if not page.get("has_more"):
                break
            cursor = page["next_cursor"]
        return states, "; ".join(dict.fromkeys(notes)) or None
    except Exception as exc:  # an unreadable observation is unknown, never evidence of running
        return {}, f"live session inventory unreadable: {exc}"


# ----------------------------------------------------------------------------- the posture

# @beacon[
#   id=oc-posture@band,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Classify a family's pace ratio into wall (every fresh login within WALL_MARGIN=3.0 pts of aim or >=100%), cold (<0.7), on line (<=1.3) or hot (>1.3), and bump cold/on line up one band during provider peak hours.,
# ]
def _band(ratio, logins, aim, peak_now) -> str | None:
    """wall only when every login with a reading is within 3 points of the aim or at its limit; else the ratio's
    band. One login at 100% beside one with room is no wall: its line of 0 is in the sum, and the ratio decides."""
    used = [l["used"] for l in logins if l["used"] is not None]
    if used and all(u >= aim - WALL_MARGIN or u >= 100.0 for u in used):
        return "wall"
    if ratio is None:
        return None
    band = "cold" if ratio < COLD_BELOW else "on line" if ratio <= HOT_OVER else "hot"
    if peak_now and band != "hot":
        band = BANDS[BANDS.index(band) + 1]  # peak hours read one band hotter
    return band


# @beacon[
#   id=oc-posture@neon_logins,
#   slice_labels=opc-allocator-agent,opc-neon-usage,
#   kind=ast,
#   comment=Project one normalized Neon account observation or the explicitly pooled fallback onto existing pacing; signed-out projections and validation_required accounts never count as fresh capacity, preserving account provenance and unknown burn.,
# ]
def neon_logins(reading, now, aim):
    """Project a normalized account; signed-out projections and validation_required never supply fresh capacity."""
    data = reading.get("provider_data") or {}
    good = (reading.get("ok") is True and not reading.get("stale")
            and data.get("signed_in") is not False and data.get("validation_required") is not True)
    windows = reading.get("windows") or [{"id": key} for key in ("5h", "weekly")]
    rates = data.get("burn_per_hour") or {}
    projected_windows = set(data.get("projected_windows") or ())
    logins = []
    for window in windows:
        reset = window.get("resets_at") if good else None
        left = (reset - now) / 3600 if reset is not None and reset > now else None
        used = window.get("percent_used") if good else None
        line, refilled = login_line(used, left, period_hours(window), aim)
        burns = rates.get(window["id"]) or ((window.get("pace") or {}).get("burn_per_hour") or {})
        logins.append({
            "family": "neon", "provider": "neon", "account": (reading.get("account") or {}).get("label", "host"),
            "window": window["id"], "used": used, "resets_at": reset, "hours_left": left,
            "line": line, "refilled": refilled, "burn_h1": (burns.get("h1") or {}).get("rate") if good else None,
            "burn_h6": (burns.get("h6") or {}).get("rate") if good else None,
            "span_h6": (burns.get("h6") or {}).get("measured_over_hours") if good else None,
            "state": "validation_required" if data.get("validation_required") is True else None,
            "estimated": bool(data.get("estimated")),
            "measurement": data.get("measurement", "unknown"), "attribution": data.get("attribution"),
            "signed_in": data.get("signed_in"),
            "validation_required": bool(data.get("validation_required")),
            "validation_since": data.get("validation_since"),
            "validation_url": data.get("validation_url"),
            "projected_full_after_reset": window["id"] in projected_windows,
            "age_minutes": reading["age_seconds"] / 60 if reading.get("age_seconds") is not None else None,
            "stale": not good, "peak_now": False,
        })
    return logins


# @beacon[
#   id=oc-posture@family_table,
#   slice_labels=opc-allocator-agent,opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Build per-family posture rows: fresh window room at aim (95%, less Claude's 10 pts/day buffer), 1 h and 6 h burn, ratio to line and _band verdict (cold <0.7, on line <=1.3, hot >1.3, wall within 3 pts or >=100%, +1 peak-hour bump; exhausted Claude buffer with burn6>0 -> hot); stale meters add no room and missing Neon burn stays unknown.,
# ]
def family_table(logins: list[dict], spend: dict, *, aim: float, buffer_a_day: float) -> list[dict]:
    """Aggregate only fresh logins, retaining stale rows as evidence; no fresh reading means unknown.
    Each family keeps its window kinds; ``spend`` carries Claude's program shares.
    Neon retains absent burn as unknown, rather than deriving a cold ratio from zero."""
    families: dict[str, dict] = {}
    for login in logins:
        families.setdefault(login["family"], {}).setdefault(login["window"], []).append(login)
    meter_order = list(meter_families().values())
    peaks = peak_families()
    primaries = primary_windows()
    table = []
    for family in sorted(families, key=lambda f: meter_order.index(f) if f in meter_order else len(meter_order)):
        kinds = []
        for window, members in sorted(families[family].items()):
            fresh = [m for m in members if not m["stale"]]
            lines = [m["line"] for m in fresh if m["line"] is not None]
            line = sum(lines) if lines else None
            lowered = sum(m["lowered_line"] for m in fresh if m["lowered_line"] is not None) if lines else None
            burn_h1 = (sum(m["burn_h1"] or 0.0 for m in fresh) if fresh and
                       (family != "neon" or any(m["burn_h1"] is not None for m in fresh)) else None)
            burn_h6 = (sum(m["burn_h6"] or 0.0 for m in fresh) if fresh and
                       (family != "neon" or any(m["burn_h6"] is not None for m in fresh)) else None)
            row = {"window": window, "line": line, "lowered_line": lowered if lowered != line else None,
                   "burn_h1": burn_h1, "burn_h6": burn_h6, "stale": not fresh,
                   "peak_now": any(m["peak_now"] for m in fresh)}
            basis = lowered if lowered is not None else line
            if family == "claude" and basis is not None:
                buffer = buffer_a_day / 24.0
                share6, share1 = spend.get("claude_program_share_h6", 1.0), spend.get("claude_program_share_h1", 1.0)
                row.update({"buffer": buffer, "line_after_buffer": basis - buffer,
                            "programs_burn_h6": burn_h6 * share6, "programs_burn_h1": burn_h1 * share1})
                denominator, burn6, burn1 = basis - buffer, burn_h6 * share6, burn_h1 * share1
            else:
                denominator, burn6, burn1 = basis, burn_h6, burn_h1
            if denominator is not None and denominator > 0:
                row["ratio"] = burn6 / denominator if burn6 is not None else None
                row["ratio_h1"] = burn1 / denominator if burn1 is not None else None
            else:
                row["ratio"] = row["ratio_h1"] = None
            row["band"] = _band(row["ratio"], fresh, aim, row["peak_now"] and family in peaks)
            if row["band"] is None and denominator is not None and denominator <= 0 and burn6 is not None and burn6 > 0:
                row["band"] = "hot"  # no room left after the buffer, and programs still burn
            row["logins"] = members
            kinds.append(row)
        banded = [k for k in kinds if k["band"]]
        worst = (max(banded, key=lambda k: (BANDS.index(k["band"]), k["window"] == primaries.get(family)))
                 if banded else None)
        table.append({"family": family, "band": worst["band"] if worst else None,
                      "decided_by": worst["window"] if worst else None, "windows": kinds})
    return table


def aggregate_spend(calls: list[dict], *, now: float, family_points: dict[str, float]) -> dict:
    """Per program and family: API dollars, points and role groups; outside programs by lane;
    Claude's program share of its API dollars over six hours and over the last hour."""
    totals: dict[str, float] = {}
    programs: dict[str, dict] = {}
    outside: dict[str, dict[str, float]] = {}
    claude = {"h6": 0.0, "h6_programs": 0.0, "h1": 0.0, "h1_programs": 0.0}
    for call in calls:
        family = spend_family(call["provider"])
        usd = float(call["api_proxy_usd"] or 0.0)
        totals[family] = totals.get(family, 0.0) + usd
        program = program_of_row(call["stamp_program"], call["program_root"], call["program_kind"])
        if family == "claude":
            claude["h6"] += usd
            claude["h6_programs"] += usd if program else 0.0
            if call["timestamp"] >= now - 3600:
                claude["h1"] += usd
                claude["h1_programs"] += usd if program else 0.0
        if not program:
            lane = outside_lane(call["program_root"], accounting_owner=call.get("accounting_owner"))
            outside.setdefault(family, {}).setdefault(lane, 0.0)
            outside[family][lane] += usd
            continue
        entry = programs.setdefault(program, {"program": program, "name": call["program_name"],
                                              "last_call": None, "families": {}})
        entry["last_call"] = max(entry["last_call"] or 0.0, call["timestamp"])
        fam = entry["families"].setdefault(family, {"usd": 0.0, "usd_h1": 0.0, "calls": 0, "groups": {}})
        fam["usd"] += usd
        if call["timestamp"] >= now - 3600:
            fam["usd_h1"] += usd
        fam["calls"] += 1
        group = fam["groups"].setdefault(role_group(call["row_code"], call["seat_role"], call["agent"],
                                                    call["title"]),
                                         {"usd": 0.0, "sessions": set(), "last_call": 0.0})
        group["usd"] += usd
        group["sessions"].add(call["session_id"])
        group["last_call"] = max(group["last_call"], call["timestamp"])
    factor = api_point_rates(totals, family_points)
    for entry in programs.values():
        for family, fam in entry["families"].items():
            rate = factor.get(family)
            fam["points"] = None if rate is None else fam["usd"] * rate
            for group in fam["groups"].values():
                group["points"] = None if rate is None else group["usd"] * rate
                group["landed"] = group["last_call"] < now - LANDED_AFTER
                group["sessions"] = len(group["sessions"])
    lanes = {family: {lane: {"usd": usd, "points": None if factor.get(family) is None else usd * factor[family]}
                      for lane, usd in sorted(by_lane.items())}
             for family, by_lane in sorted(outside.items())}
    return {"programs": programs, "outside": lanes, "usd": totals,
            "claude_program_share_h6": claude["h6_programs"] / claude["h6"] if claude["h6"] else 0.0,
            "claude_program_share_h1": claude["h1_programs"] / claude["h1"] if claude["h1"] else 0.0}


def _room_lost(login, aim) -> float:
    if login["used"] is None or login["hours_left"] is None:
        return 0.0
    return max(0.0, (aim - login["used"]) - max(login["burn_h6"] or 0.0, 0.0) * login["hours_left"])


def _crossing_hours(login, aim) -> float | None:
    burn = login["burn_h6"] or 0.0
    if login["used"] is None or burn <= 0:
        return None
    return max(aim - login["used"], 0.0) / burn


# @beacon[
#   id=oc-posture@propose_logins,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=A4 login proposals never count stale meters as room or switch advice; an unknown selected meter stays unknown. Keep the stored sign-in rule only for the stored route: a witnessed annual route survives a monthly lapse, while stale or replaced annual observations cannot move the selector.,
# ]
def propose_logins(logins: list[dict], selected: dict, *, now: float, aim: float, next_wake_h: float,
                   claude_logins=()) -> list[dict]:
    """Propose from fresh quota, keeping unknown quota separate from the existing sign-in alternatives."""
    from oc_usage import CLAUDE_ANNUAL_SOURCE, claude_observation_current

    primaries = primary_windows()
    proposals = []
    for family in ("claude", "chatgpt"):
        auth = {item["label"]: item for item in claude_logins} if family == "claude" else {}
        annual = {label: login["credential_binding"] for label, login in auth.items()
                  if isinstance(login.get("credential_binding"), dict)}
        members = [l for l in logins if l["family"] == family and l["window"] == primaries[family]]
        if family == "claude":
            members = [
                l for l in members
                if (l.get("reading_source") != CLAUDE_ANNUAL_SOURCE
                    or (not l.get("stale") and (not auth or
                        l.get("credential_binding") == annual.get(l["account"]))))
                and (l["account"] not in annual
                     or (not l.get("stale") and l.get("used") is not None
                         and claude_observation_current(l.get("observed_at"), now)
                         and l.get("hours_left") is not None
                         and (l.get("reading_source") == CLAUDE_ANNUAL_SOURCE
                              or auth[l["account"]].get("state") not in ("signed_out", "expired"))))
            ]
        if not members and not auth:
            continue
        choice = (selected.get(family) or {}).get("account")
        current = next((l for l in members if l["account"] == choice), None)
        denied = {label for label, login in auth.items() if login.get("provider_rejected") is True}
        others = [l for l in members if l is not current and l["account"] not in denied]
        proposal = {"family": family, "selected": choice, "selected_source": (selected.get(family) or {}).get("source"),
                    "proposal": "stay", "to": None, "switch_by": None, "why": ""}
        unusable = {label for label, login in auth.items()
                    if label not in annual and login.get("usable_for_new_work") is False}
        if choice in unusable:
            meters = {l["account"]: l for l in others}
            ready = []
            for label, login in auth.items():
                if label in unusable or label in denied:
                    continue
                meter = meters.get(label) or {}
                used = None if meter.get("stale") else meter.get("used")
                if used is None or used < aim:
                    ready.append((label not in annual and login.get("usable_for_new_work") is not True, used is None,
                                  meter.get("hours_left") or float("inf"), label))
            proposal["why"] = auth[choice]["warning"]
            proposal["selected_usable_for_new_work"] = False
            if ready:
                auth_unknown, quota_unknown, _, label = min(ready)
                detail = f"; {label} is an alternative for new work"
                if auth_unknown or quota_unknown:
                    detail += f" ({'sign-in state' if auth_unknown else 'quota'} unknown)"
                proposal.update(proposal="switch", to=label, why=proposal["why"] + detail)
            else:
                proposal["why"] += "; no alternative with room or an unknown meter"
            proposals.append(proposal)
            continue
        if current is not None and (current.get("stale") or current["used"] is None):
            proposal["why"] = f"{choice}: current {primaries[family]} quota unknown"
            proposals.append(proposal)
            continue
        members = [l for l in members if l["account"] not in unusable
                   and not l.get("stale") and l["used"] is not None]
        others = [l for l in members if l is not current and l["account"] not in denied]
        if current is None:
            if choice in annual:
                proposal["why"] = (f"{choice}: current provider rejection" if choice in denied else
                                   f"{choice} has an observed annual route; current weekly quota unknown")
                proposals.append(proposal)
                continue
            ready = sorted((l for l in members if l["account"] not in denied and (l["used"] or 0) < 90
                            and l["hours_left"] is not None),
                           key=lambda l: l["hours_left"])
            if ready:
                proposal.update(proposal="switch", to=ready[0]["account"],
                                why="no known selected login; the login under 90% that resets soonest")
            proposals.append(proposal)
            continue
        crossing = _crossing_hours(current, aim)
        crosses_now = (current["used"] or 0) >= aim or (crossing is not None and crossing <= next_wake_h)
        if family == "claude":
            ready = sorted((l for l in others if (l["used"] or 0) < 90 and l["hours_left"] is not None
                            and aim - (l["used"] or 0) >= 10), key=lambda l: l["hours_left"])
            expiring = sorted((l for l in others if l["hours_left"] is not None and l["hours_left"] <= 36
                               and _room_lost(l, aim) >= 15 and current["hours_left"] is not None
                               and l["hours_left"] < current["hours_left"]), key=lambda l: l["hours_left"])
            if crosses_now and ready:
                proposal.update(proposal="switch", to=ready[0]["account"],
                                why=f"{choice} reaches {aim:.0f}% before the next wake; {ready[0]['account']} is "
                                    f"under 90% and resets soonest")
            elif expiring:
                lost = _room_lost(expiring[0], aim)
                proposal.update(proposal="switch", to=expiring[0]["account"],
                                why=f"{expiring[0]['account']} would lose about {lost:.1f} points at its reset in "
                                    f"{expiring[0]['hours_left']:.1f} h, sooner than {choice}'s")
            else:
                used_text = "unknown usage" if current["used"] is None else f"{current['used']:.1f}%"
                proposal["why"] = (f"{choice} at {used_text}" +
                                   ("" if crossing is None else f"; at its 6 h burn it reaches {aim:.0f}% in "
                                                                f"{crossing:.1f} h") +
                                   "; no other login has room expiring sooner")
        else:
            other = next(iter(sorted(others, key=lambda l: l["used"] or 0)), None)
            unstarted = other is not None and (other["used"] or 0) <= 0 and not (other["burn_h6"] or 0)
            room = None if other is None else aim - (other["used"] or 0)
            if crosses_now and other is not None and room >= 10:
                proposal.update(proposal="switch", to=other["account"],
                                why=f"{choice} crosses {aim:.0f}% before the next wake; {other['account']} has "
                                    f"{room:.1f} points")
            elif (other is not None and not unstarted and other["hours_left"] is not None
                  and other["hours_left"] <= 24 and _room_lost(other, aim) >= 20):
                proposal.update(proposal="switch", to=other["account"],
                                why=f"{other['account']} would lose about {_room_lost(other, aim):.1f} points "
                                    f"within 24 h")
            else:
                if crossing is not None and other is not None and room >= 10:
                    proposal.update(to=other["account"], switch_by=iso(now + crossing * 3600))
                proposal["why"] = (f"{choice} at {current['used']:.1f}%" +
                                   ("" if crossing is None else
                                    f"; at its 6 h burn it crosses {aim:.0f}% about {hm(now + crossing * 3600)} UTC"
                                    + (f": move to {other['account']} ({room:.1f} points"
                                       f"{', its week not started' if unstarted else ''}) before then"
                                       if other is not None and room >= 10 else "")))
        proposals.append(proposal)
    return proposals


def _mark_spikes_started(rows: list[tuple[dict, float]], now: float) -> None:
    """Record each observed first spend durably, with its version witness; a refused write is never fatal."""
    try:
        from engine.alloc import UNSET, Allocator
        from engine.store import Store
        store = Store.open()
    except Exception:  # noqa: BLE001 - an unadmitted or absent store leaves the reading advisory
        return
    try:
        writer = Allocator(store)
        for raw, first in rows:
            try:
                writer.mark_spike_started(spike_id=str(raw["spike_id"]), first_spend_at=first,
                                          expected_version=raw.get("version", UNSET), now=now,
                                          updated_by="oc_posture")
            except Exception:  # noqa: BLE001 - a stale or unknown spike never fails the posture
                continue
    except Exception:  # noqa: BLE001 - the writer's own setup failure is the same advisory outcome
        return
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001 - an already-closed store closes nothing
            pass


# @beacon[
#   id=oc-posture@build_posture,
#   slice_labels=opc-allocator-agent,opc-neon-usage,opc-allocator,
#   kind=ast,
#   comment=Join quota burn bands, selected_logins, login proposals, Room execution truth (read_view), ProgramCards, pauses and seals; live runs have two side effects: _mark_spikes_started opens writable Store.open() to mark started spikes in alloc_spikes (swallowing exceptions) and oc_subscriptions.read_all('neon', renew='never') reads/caches Neon observations; passes read_only=False to read_logins.,
# ]
def build_posture(conn, *, now: float, replay: bool, queue: dict | None, queue_source: str,
                  queue_error: str | None, view: dict | None, view_error: str | None,
                  aim: float = AIM, buffer_a_day: float = BUFFER_POINTS_A_DAY,
                  next_wake_minutes: float = NEXT_WAKE_MINUTES, seals: set[str] | None = None,
                  db_path: Path | None = None, claude_logins=(), cards=None, pauses=None) -> dict:
    """Join measured quota and spend with Room execution truth; recent calls and paused state remain separate."""
    until = now  # every read stops at the moment: readings at or before it, calls before it
    pauses = {} if replay else (pauses or {})
    queue = queue or {"entries": [], "spikes": [], "warnings": []}
    entries = queue["entries"]
    by_words = {e["words"].lower(): e["program"] for e in entries}
    seals = set() if seals is None else seals
    warnings = list(queue["warnings"])
    if queue_error:
        warnings.append(queue_error)
    if view_error:
        warnings.append(view_error)

    spikes = []
    started = []
    for raw in queue["spikes"]:
        names = raw.get("programs") or raw.get("for") or []
        names = names if isinstance(names, list) else [names]
        handles = [str(n) if str(n).startswith("[ap:") else by_words.get(str(n).strip().lower()) for n in names]
        start = raw.get("starts_at") if raw.get("starts_at") is not None else parse_moment(raw.get("from"))
        first = (first_spend_after(conn, [h for h in handles if h], start - SPIKE_EARLY, until)
                 if start is not None else None)
        spike = {"for": names, "programs": handles, "from": raw.get("from"), "starts_at": start,
                 "pace": raw.get("pace"), "release_by": raw.get("release_by"),
                 "why": raw.get("why") if raw.get("why") is not None else raw.get("note"),
                 "on": raw.get("on"),
                 "families": raw.get("families") if "families" in raw else raw.get("on"),
                 "first_spend": iso(first)}
        spike["state"] = spike_state(spike, now, first)
        if spike["state"] != "started" and raw.get("state") == "started":
            spike["state"] = "started"   # a durable first spend stays started whatever the window now holds
        spikes.append(spike)
        if first is not None and raw.get("spike_id") and raw.get("state") in ("pending", "late"):
            started.append((raw, first))
    if started and not replay:
        _mark_spikes_started(started, now)

    logins, balances = read_logins(conn, now, until, aim, db_path)
    native_readings = None if replay else subscription_readings("neon", renew="never")
    capacity_readings = []
    if native_readings:
        named = [row for row in native_readings if (row.get("account") or {}).get("label") not in ("host", "unattributed")]
        capacity_readings = named or [row for row in native_readings if (row.get("account") or {}).get("label") == "unattributed"]
        capacity_readings = capacity_readings or [row for row in native_readings if (row.get("account") or {}).get("label") == "host"]
        for reading in capacity_readings:
            logins.extend(neon_logins(reading, now, aim))
    for login in logins:
        factor = spike_factor(login["family"], login["resets_at"], spikes)
        login["lowered_line"] = None if login["line"] is None else login["line"] * factor
    calls = read_spend(conn, now - SPEND_WINDOW, until)
    spend = aggregate_spend(calls, now=now, family_points=primary_family_points(logins))
    families = family_table(logins, spend, aim=aim, buffer_a_day=buffer_a_day)
    if native_readings:
        native_family = next(row for row in families if row["family"] == "neon")
        pooled = all((row.get("account") or {}).get("label") == "host" for row in capacity_readings)
        first = capacity_readings[0]
        active_reading = next((row for row in native_readings
                               if (row.get("account") or {}).get("active") is True), None)
        active_data = (active_reading.get("provider_data") or {}) if active_reading else {}
        active_attr = (active_data.get("attribution") or {}).get("kind")
        if active_attr is None and active_data.get("signed_in") is True:
            active_attr = "native_verified"
        validation_required = bool(active_data.get("validation_required"))
        native_family.update(meter="estimate" if pooled else "account observations", estimated=pooled,
                             source=first["source"], note=" ".join(first.get("notes") or []),
                             error=active_reading.get("error") if validation_required and active_reading else first.get("error"),
                             evidence=first.get("provider_data") or {},
                             accounts=native_readings,
                             enrolled_account_count=sum((row.get("account") or {}).get("origin") == "file"
                                                        and (row.get("account") or {}).get("label") != "host"
                                                        for row in native_readings),
                             active_account=(active_reading.get("account") or {}).get("label") if active_reading else None,
                             active_attribution=active_attr,
                             validation_required=validation_required,
                             validation_since=active_data.get("validation_since") if validation_required else None,
                             validation_url=active_data.get("validation_url") if validation_required else None,
                             closed_reason="validation_required" if validation_required else None,
                             band_scope=("pooled unattributed history" if pooled else
                                         "current native observation; account identity unknown"
                                         if (first.get("account") or {}).get("label") == "unattributed" else
                                         "named account observations; pooled history excluded"))
        for window in native_family["windows"]:
            window["estimated"] = pooled
    # Current launch capability is not a historical meter observation.
    for native in (() if replay else native_quick_workers().values()):
        family = native.get("family")
        if family and native.get("quota_note") and not any(row["family"] == family for row in families):
            families.append({"family": family, "band": None, "decided_by": None, "windows": [],
                             "meter": "unmetered", "note": native["quota_note"]})
    selected = selected_logins(conn, until, replay)
    for login in logins:
        login["selected"] = (selected.get(login["family"]) or {}).get("account") == login["account"]
    claude_logins = [] if replay else list(claude_logins)
    proposals = propose_logins(logins, selected, now=now, aim=aim, next_wake_h=next_wake_minutes / 60.0,
                              claude_logins=claude_logins)

    from oc_view_now import program_kind
    listed = {e["program"] for e in entries}
    lasts = last_calls(conn, sorted(listed), until)
    view = view or {}
    cards = {} if replay else (cards or {})
    programs = []
    for entry in entries:
        programs.append({**entry, "listed": True, "spend": spend["programs"].get(entry["program"]),
                         "last_call": lasts.get(entry["program"])})
    for key in sorted(set(spend["programs"]) | set(view),
                      key=lambda k: -sum(f.get("points") or 0.0 for f in
                                         spend["programs"].get(k, {}).get("families", {}).values())):
        if key not in listed:
            item = spend["programs"].get(key)
            words = re.sub(r"^(PROGRAM\s*·\s*|⚡\s*)", "",
                           str((item or {}).get("name") or view.get(key, {}).get("words") or key))
            programs.append({"program": key, "words": words[:70], "listed": False, "spend": item,
                             "rank": len(entries) + len(programs) + 1, "class": "important", "care": "flexible",
                             "held": False, "unlined": False, "last_call": (item or {}).get("last_call")})
    drift, released_holds, holds = [], [], []
    for program in programs:
        handle, live = program["program"], view.get(program["program"])
        last = program["last_call"]
        active = last is not None and last >= now - LANDED_AFTER
        program["recent_call"] = active
        program["paused"] = handle in pauses or bool(live and (live.get("paused") or live.get("group") == "paused"))
        program["running"] = False if program["paused"] else (live or {}).get("turn_live")
        program["view"] = live if live else ("not replayable" if replay else None)
        program["sealed"] = handle in seals or bool(live and live.get("sealed"))
        card = cards.get(handle) or {}
        # quick or full ([ap:72T3YU]): the card's recorded kind, else the live row's (read_view: its card's, else
        # Meta's), else unknown; the spend name's words ("⚡ …", "PROGRAM …") never decide it
        program["kind"] = program_kind(card, held=(live or {}).get("kind"))
        result, resumed = card.get("result") or {}, card.get("resumed_at") or 0
        program["dormant"] = (result.get("state") == "done" and resumed <= (result.get("at") or 0)
                              and program["running"] is False)
        waiting_dan = result.get("state") == "halted" and resumed <= (result.get("at") or 0)
        program["governed"] = bool(program["running"] and not program.get("held") and
                                   not program.get("unlined") and not program["sealed"])
        program["governance"] = ("governed at defaults" if program["governed"] and not program["listed"]
                                 else "governed" if program["governed"] else
                                 "done, dormant" if program["dormant"] else "not governed")
        words = f"{program['words']} {handle}"
        met, release_why = hold_release(program, card, seals, now)
        program["hold_released"], program["release_status"] = met, release_why
        if program.get("held"):
            if "unreadable" in release_why or "unknown" in release_why:
                warnings.append(f"{handle}: {release_why}")
            holds.append({"program": handle, "release": program.get("release"), "met": met, "why": release_why,
                          "command": f'oc.sh allocator_queue lift "{handle}"'})
            if met:
                released_holds.append(holds[-1])
        if program["listed"]:
            if program["sealed"]:
                drift.append(f"{words} is sealed: its entry goes (a mechanical removal, said in the next notice)")
            elif program["dormant"]:
                continue
            elif program["held"] and program["running"] and not met:
                drift.append(f"{words} is held but running")
            elif not program["held"] and (last is None or last < now - QUIET_DRIFT) and not (
                    program.get("unlined") or waiting_dan or (live or {}).get("group") == "needs_you" or
                    (live or {}).get("group") == "needs-you" or resumed > now - 3 * 3600 or
                    # Dan's ⏸ (U03): set aside on purpose, so never "finished?" (Program Core's answer, or NOW's group)
                    handle in pauses or (live or {}).get("group") == "paused"):
                drift.append(f"{words}: no calls for 24 h and no hold: finished? hold it or remove it")
            if program["held"] and not program["hold"]:
                drift.append(f"{words}: a hold with no reason")
            for blocker in program.get("blockers") or program.get("blocker_programs") or ():
                if blocker in seals and blocker != handle:
                    drift.append(f"{words}: its hold names {blocker}, now sealed: is the hold's reason met?")
        elif program["running"] and program["kind"] == "full" and not program["sealed"]:
            drift.append(f"{words} is running but not on the status page")
    for spike in spikes:
        if spike["state"] == "expired":
            drift.append(f"the spike for {', '.join(map(str, spike['for']))} passed its release_by with no spend: "
                         f"it goes (a mechanical removal, said in the next notice)")

    runaways = []
    for family in families:
        for window in family["windows"]:
            if (not window["stale"] and window["burn_h1"] is not None and window["burn_h6"] is not None
                    and window["burn_h1"] >= 3 and window["burn_h1"] > 3 * window["burn_h6"]):
                contributors = sorted(
                    ({"program": p["program"], "words": p["words"], "class": p["class"],
                      "usd_h1": ((p.get("spend") or {}).get("families", {}).get(family["family"]) or {}).get("usd_h1", 0)}
                     for p in programs), key=lambda p: -p["usd_h1"])
                runaways.append({"family": family["family"], "window": window["window"],
                                 "burn_h1": window["burn_h1"], "burn_h6": window["burn_h6"],
                                 "contributors": [p for p in contributors if p["usd_h1"] > 0]})
    return {"schema": "oc-posture/1", "at": iso(now), "replay": replay, "aim": aim,
            "buffer_points_a_day": buffer_a_day, "next_wake_minutes": next_wake_minutes,
            "families": families, "balances": balances, "logins": proposals, "selected": selected,
            "claude_logins": claude_logins,
            "spikes": spikes, "programs": programs, "outside_programs": spend["outside"],
            "usd_by_family_h6": spend["usd"], "drift": drift, "holds": holds,
            "released_holds": released_holds, "runaways": runaways,
            "queue": {"source": queue_source, "entries": len(entries), "error": queue_error,
                      "current_page": True},
            "liveness": "live busy-session observations and calls" if not replay else
                        "calls before --at (live session inventory is not replayable)",
            "warnings": warnings}


# @beacon[
#   id=oc-posture@hold_release,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Report only the hold's named release evidence from its typed release_kind: a card resume in a later whole second than held_at, every normalized blocker sealed, or the stated clock reached; a manual hold is Dan's alone. Prose is never parsed for program handles, missing legacy dates and unknown forms stay visible with the command that clears them, and running alone proves no resume.,
# ]
def hold_release(entry, card, seals, now):
    """Only the named event releases a hold; running is never resume evidence. Both moments compare in whole
    seconds, so a hold re-dated after the card's stamp (a keep-hold resume) never reads as released by it."""
    if not entry.get("held"):
        return False, None
    release = entry.get("release")
    kind = entry.get("release_kind")
    if kind is None:
        text = str(release if release is not None else "resume").strip()
        kind = ("resume" if text in ("", "resume") else
                "manual" if text in ("dan", "manual") else
                "sealed" if text.startswith("sealed ") else
                "at" if text.startswith("at ") else "unknown")
    try:
        if kind == "resume":
            held_at = entry.get("held_at")
            if not isinstance(held_at, (int, float)) or isinstance(held_at, bool):
                held_at = parse_moment(held_at)
            else:
                held_at = float(held_at)
            if held_at is None:
                return False, "no held_at: lifted by the next resume, or allocator_queue lift"
            resumed = float((card or {}).get("resumed_at") or 0)
            return math.floor(resumed) > math.floor(held_at), "resume must be later than held_at"
        if kind == "manual":
            return False, "Dan lifts this hold with allocator_queue lift"
        if kind == "sealed":
            blockers = entry.get("blockers")
            if not blockers:
                blockers = entry.get("blocker_programs")
            if not blockers and isinstance(release, str) and release.startswith("sealed "):
                blockers = [token for token in release[7:].split() if token]
            blockers = [str(b).strip() for b in blockers or () if str(b).strip()]
            if not blockers:
                return False, "a sealed hold with no named blocker; allocator_queue lift"
            waiting = [b for b in blockers if b not in seals]
            return not waiting, f"waiting for {', '.join(waiting or blockers)} to be sealed"
        if kind == "at":
            moment = entry.get("release_at")
            if not isinstance(moment, (int, float)) or isinstance(moment, bool):
                text = str(release or "")
                moment = parse_moment(text[3:]) if text.startswith("at ") else None
            return (moment is not None and now >= moment,
                    f"release at {iso(moment) if moment is not None else release}")
    except (ValueError, TypeError):
        return False, f"unreadable release or held_at: {release}; next resume or allocator_queue lift"
    return False, f"unknown release {release!r}; allocator_queue lift"


# ----------------------------------------------------------------------------- output

def _clean(value):
    """Round for JSON: points, rates and ratios to two decimals, percents and hours to one."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(item, float):
                one = key in ("used", "hours_left", "age_minutes", "span_h6")
                out[key] = r1(item) if one else r2(item)
            elif key in ("resets_at", "last_call") and isinstance(item, (int, float)):
                out[key] = iso(item)
            else:
                out[key] = _clean(item)
        return out
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, float):
        return r2(value)
    return value


def _f(value, digits=1) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def _clip(text: str | None, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(limit - 1, 1)].rstrip() + "…"


def _program_burn(program: dict) -> tuple[float, float]:
    fams = ((program.get("spend") or {}).get("families") or {}).values()
    return (sum(f.get("points") or 0.0 for f in fams), sum(f.get("usd") or 0.0 for f in fams))


def _select_programs(programs: list[dict], *, show_all: bool,
                     limit: int = DEFAULT_PROGRAM_LIMIT) -> tuple[list[dict], int]:
    """Keep every running, governed or held program plus the top `limit` 6 h burners; cap the rest."""
    if show_all:
        return list(programs), 0
    scored = [(i, _program_burn(p)) for i, p in enumerate(programs)]
    top_burners = {i for i, score in sorted((x for x in scored if x[1] > (0.0, 0.0)),
                                            key=lambda x: x[1], reverse=True)[:limit]}
    shown = [p for i, p in enumerate(programs)
             if p.get("running") or p.get("governed") or p.get("held") or p.get("hold_released")
             or i in top_burners]
    return shown, len(programs) - len(shown)


def render(report: dict, *, show_all: bool = False) -> str:
    """Print account-aware bands with explicit Neon enrollment, attribution and pooled diagnostics.

    Default text keeps every running, governed and held program plus the top 15 six-hour burners and ends
    omitted quiet/low-burn rows with oc_common.cap_line; pass show_all=True (--all) for the full list."""
    out = [f"Posture · {report['at']} ({'replay: nothing after this moment is read' if report['replay'] else 'live'})"
           f" · aim {report['aim']:.0f}% · Claude buffer {report['buffer_points_a_day']:.0f} points a day"]
    out.append("FAMILY / login       USED   RESETS (h left)       LINE  LOWERED  BURN 1h · 6h   RATIO 6h · 1h  BAND")
    for family in report["families"]:
        if family["family"] == "neon" and "accounts" in family:
            active_label = family.get("active_account") or "unknown"
            active_desc = (f"signed-in {active_label} (native_verified)"
                           if family.get("active_attribution") == "native_verified"
                           else f"current {active_label}")
            closed_tail = " · CLOSED (validation_required)" if family.get("validation_required") else ""
            out.append(f"Neon accounts: {family['enrolled_account_count']} enrolled · {active_desc}"
                       f"{closed_tail} · {family['band_scope']}")
            for account in family["accounts"]:
                data = account.get("provider_data") or {}
                if data.get("validation_required") is True:
                    since_raw = data.get("validation_since")
                    since_text = iso(since_raw) if isinstance(since_raw, (int, float)) else (since_raw or "unknown")
                    out.append(f"  {account['id']} · BLOCKED · validation_required · "
                               f"Google asks to verify the account (since {since_text})")
                    if data.get("validation_url"):
                        out.append(f"    verify: open {data['validation_url']} and complete Google's second verification")
                elif data.get("signed_in") is False:
                    projected = data.get("projected_windows") or []
                    if projected:
                        out.append(f"  {account['id']} · signed out · projected full after reset "
                                   f"({', '.join(projected)}; not a reading) · "
                                   f"observed {account.get('observed_at') or 'unknown'}")
                    else:
                        resets = ", ".join(f"{w.get('id')}:{hm(w.get('resets_at')) if isinstance(w.get('resets_at'), (int, float)) else (w.get('resets_at') or '—')}"
                                           for w in account.get("windows") or [] if isinstance(w, dict))
                        out.append(f"  {account['id']} · signed out · no live reading"
                                   + (f" · resets {resets}" if resets else "")
                                   + f" · observed {account.get('observed_at') or 'unknown'}")
                else:
                    skip_tail = (f" · last read skipped ({data.get('last_skip_reason')})"
                                 if data.get("last_read_status") == "skipped" and data.get("last_skip_reason") else "")
                    out.append(f"  {account['id']} · {data.get('measurement', 'unknown')} · "
                               f"{data.get('observation_state', 'missing')} · "
                               f"attribution {(data.get('attribution') or {}).get('kind', 'unknown')} · "
                               f"observed {account.get('observed_at') or 'unknown'}{skip_tail}")
        if family.get("meter") == "unmetered":
            out.append(f"  → {family['family']} unmetered · {family['note']}")
            continue
        estimated = " (estimated)" if family.get("estimated") else ""
        if estimated:
            out.append(f"{family['family']} · estimated · {family['note']}")
            if family.get("error"):
                out.append(f"  {family['error']}")
        for kind in family["windows"]:
            claude = " (programs " + _f(kind.get("programs_burn_h6")) + ", line less buffer " + \
                _f(kind.get("line_after_buffer")) + ")" if "buffer" in kind else ""
            out.append(f"{family['family']:<8} {kind['window']:<11}        {'':<21} {_f(kind['line']):>5}  "
                       f"{_f(kind['lowered_line']):>7}  {_f(kind['burn_h1']):>5} · {_f(kind['burn_h6']):<5}"
                       f"  {_f(kind['ratio']):>5} · {_f(kind['ratio_h1']):<5}  {kind['band'] or 'unknown'}"
                       f"{estimated}{' (stale)' if kind['stale'] else ''}{' (peak)' if kind['peak_now'] else ''}{claude}")
            for login in kind["logins"]:
                left = "" if login["hours_left"] is None else f"({login['hours_left']:.1f})"
                lowered = login["lowered_line"] if login["lowered_line"] != login["line"] else None
                out.append(f"  {login['account']:<17} {_f(login['used']):>5}%  {hm(login['resets_at'])} {left:<8}"
                           f" {_f(login['line']):>5}  {_f(lowered):>7}  {_f(login['burn_h1']):>5} · "
                           f"{_f(login['burn_h6']):<5}"
                           f"{'  selected' if login.get('selected') else ''}"
                           f"{'  refilled at reset' if login['refilled'] else ''}"
                           f"{'  STALE ' + _f(login['age_minutes']) + ' min' if login['stale'] else ''}"
                           f"{'  estimated' if login['estimated'] else ''}")
        if family.get("validation_required"):
            out.append(f"  → {family['family']} BLOCKED (validation_required · closed for new seat starts)")
        elif family["band"]:
            out.append(f"  → {family['family']} {family['band']}{estimated} (decided by {family['decided_by']})")
        else:
            out.append(f"  → {family['family']} unknown{estimated}")
    for balance in report["balances"]:
        out.append(f"{balance['provider']} {balance['account']} {balance['window']}: ${_f(balance['remaining_usd'], 2)}"
                   f" left · ${_f(balance['usd_a_day_1d'], 2)}/day (1 d) · ${_f(balance['usd_a_day_7d'], 2)}/day (7 d)")
    if not any(f["family"] == "go" for f in report["families"]):
        out.append("Go (DeepSeek): no meter in the ledger; spend below in API dollars only.")
    out.append("Logins:")
    for item in report["logins"]:
        move = f"{item['proposal']}" + (f" → {item['to']}" if item["to"] else "")
        out.append(f"  {item['family']}: on {item['selected']} · {move}"
                   f"{' by ' + item['switch_by'] if item['switch_by'] else ''} · {item['why']}")
    out.extend("  " + ("⚠️ " + login["warning"] if login.get("warning") else login["message"])
               for login in report.get("claude_logins", []))
    out.append("Spikes:" + ("" if report["spikes"] else " none"))
    for spike in report["spikes"]:
        out.append(f"  for {', '.join(map(str, spike['for']))} · from {spike['from']} · pace {spike['pace']} · "
                   f"release_by {spike['release_by']} · {spike['state']}")
    out.append("Programs (six hours: points by family; role groups, landed = no call in 15 min):")
    shown_programs, omitted_programs = _select_programs(report["programs"], show_all=show_all)
    for program in shown_programs:
        live = program["view"] if isinstance(program["view"], dict) else None
        state = ("unknown" if program["running"] is None else
                 "running" if program["running"] else "done, dormant" if program["dormant"] else "idle")
        if program["running"]:
            state += " (live busy session)" if live and live.get("busy_sessions") else " (recent call)"
        elif live and live.get("reason"):
            state += f" ({live['reason']})"
        tags = []
        if program.get("listed"):
            tags.append(f"#{program['rank']} {program['class']}/{program['care']}")
            if program.get("held"):
                hold_raw = program.get("hold")
                hold_text = (hold_raw or "no reason") if show_all else (_clip(hold_raw, 72) if hold_raw else "no reason")
                tags.append(f"held: {hold_text}")
        elif show_all:
            tags.append("important/flexible")
        if not (program["governance"] == "done, dormant" and state.startswith("done, dormant")):
            tags.append(program["governance"])
        if program.get("unlined"):
            tags.append("unlined")
        if program.get("held"):
            rel = program.get("release")
            rel_status = str(program.get("release_status") or "")
            if show_all:
                tags.append(f"release {rel} · {rel_status}"
                            + (" · RELEASE MET" if program["hold_released"] else ""))
            else:
                rel_tag = f"release {rel}"
                if program.get("hold_released"):
                    rel_tag += " · RELEASE MET"
                elif any(k in rel_status for k in ("no held_at", "unreadable", "unknown")):
                    rel_tag += f" ({rel_status.split(':', 1)[0].strip()})"
                tags.append(rel_tag)
        spends = []
        for family, fam in sorted(((program.get("spend") or {}).get("families") or {}).items()):
            groups = " · ".join(f"{g} {_f(v['points']) if v['points'] is not None else '$' + _f(v['usd'], 2)}"
                                f"{' landed' if v['landed'] else ''}"
                                for g, v in sorted(fam["groups"].items(), key=lambda gv: -gv[1]["usd"]))
            total = _f(fam["points"]) if fam["points"] is not None else "$" + _f(fam["usd"], 2)
            spends.append(f"{family} {total} ({groups})")
        last = program["last_call"]
        raw_words = str(program.get("words") or "").strip()
        handle = program["program"]
        label = handle if (not raw_words or raw_words == handle) else (
            f"{raw_words if show_all else _clip(raw_words, 60)} {handle}")
        out.append(f"  {label} · {' · '.join(tags)} · {state}"
                   f"{'' if last is None else ' · last call ' + hm(last)}"
                   f"{' · ' + '; '.join(spends) if spends else ' · no spend'}")
    if tail := cap_line(omitted_programs, flag="--all", noun="programs"):
        out.append(f"  {tail}")
    for family, lanes in report["outside_programs"].items():
        parts = " · ".join(f"{lane} {_f(v['points']) if v['points'] is not None else '$' + _f(v['usd'], 2)}"
                           for lane, v in lanes.items())
        out.append(f"  outside programs, {family}: {parts}")
    out.append("Drift:" + ("" if report["drift"] else " none"))
    out.extend(f"  - {line}" for line in report["drift"])
    for hold in report.get("released_holds", []):
        out.append(f"Released hold: {hold['program']} · {hold['command']}")
    for runaway in report.get("runaways", []):
        out.append(f"Measured runaway: {runaway['family']} {runaway['window']} · "
                   f"1 h {runaway['burn_h1']:.1f}, 6 h {runaway['burn_h6']:.1f} points/h · "
                   + ", ".join(f"{p['words']} {p['program']} (${p['usd_h1']:.2f} in 1 h)"
                               for p in runaway["contributors"]))
    for warning in report["warnings"]:
        out.append(f"warning: {warning}")
    return "\n".join(out) + "\n"


# @beacon[
#   id=oc-posture@main,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Read measured posture with current cards and positively observed live busy sessions, never aggregate view counts, plus hold releases and runaway contributors. The queue, its holds and its spikes come from engine.sqlite3 behind Room (a saved JSON queue is for replay and tests only). Default text keeps every running, governed and held program plus the top 15 six-hour burners and caps quiet/low-burn rows via oc_common.cap_line (--all prints the full list). Keep separate monthly and annual login evidence; replay imports none of today's cards bindings sign-ins or liveness.,
# ]
def main(argv=None) -> int:
    """Read one ledger snapshot with live session evidence, or replay calls without live reads."""
    parser = argparse.ArgumentParser(prog="oc.sh posture", description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--all", action="store_true",
                        help="show every program in the six-hour list (including quiet and dormant)")
    parser.add_argument("--at", help="replay this past UTC moment (ISO); nothing after it is read")
    parser.add_argument("--db", default=str(quota.default_db()), help="the usage database")
    parser.add_argument("--queue", default=QUEUE_PAGE, help="the status page handle")
    parser.add_argument("--queue-file", help="read a saved JSON queue from this file instead")
    parser.add_argument("--no-queue", action="store_true", help="read no status page")
    parser.add_argument("--no-view", action="store_true", help="skip live session inventory (liveness from calls only)")
    parser.add_argument("--aim", type=float, default=AIM, help="percent each login aims for at its reset")
    parser.add_argument("--buffer", type=float, default=BUFFER_POINTS_A_DAY,
                        help="Dan's Claude buffer, points a day")
    parser.add_argument("--next-wake", type=float, default=NEXT_WAKE_MINUTES, help="minutes to the next wake")
    args = parser.parse_args(argv)
    try:
        replay = args.at is not None
        now = parse_moment(args.at) if replay else time.time()
        if replay and now > time.time():
            raise ValueError("--at must be a past moment")
    except ValueError as exc:
        print(f"oc.sh posture: {exc}", file=sys.stderr)
        return 2
    note, source, error = (_queue_from_json(args.queue_file) if args.queue_file else
                           (None, "none", None) if args.no_queue else read_queue_from_room())
    queue = note
    view, view_error = ({}, None) if (replay or args.no_view) else read_view()
    path = Path(args.db).expanduser().resolve()
    if not path.exists():
        print(f"oc.sh posture: no usage database at {path}", file=sys.stderr)
        return 2
    from oc_backend import quota_snapshot
    from oc_usage import ClaudeMeterRead

    claude_logins = []
    if not replay:
        meter = ClaudeMeterRead(now=now)
        for label, login in meter.logins().items():
            binding = meter.binding(label)
            if binding is not None:
                snap = quota_snapshot(meter.rows(), now, account={"label": label}, credential_binding=binding)
                login = {**login, "credential_binding": binding, "provider_rejected": snap["exhausted"] or
                         (snap["using_overage"] and snap["native_overage"]["state"] == "rejected")}
            claude_logins.append(login)
    from program_cards import ProgramCards, pauses as pauses_now
    cards = {} if replay else {card["root"]: card for card in ProgramCards().all().values()}
    # Program Core's pauses for the listed programs (one read of its index; unreadable → none, as before U03)
    listed = [entry["program"] for entry in (queue or {}).get("entries") or ()]
    pauses = {} if replay else {f"[ap:{core}]": pause for core, pause in pauses_now(listed).items()}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=60)) as conn:
        conn.execute("BEGIN")  # one read snapshot while the ledger keeps filling
        report = build_posture(conn, now=now, replay=replay, queue=queue, queue_source=source,
                               queue_error=error, view=view, view_error=view_error, aim=args.aim,
                               buffer_a_day=args.buffer, next_wake_minutes=args.next_wake,
                               seals=read_seals(now), db_path=path, claude_logins=claude_logins, cards=cards,
                               pauses=pauses)
    if args.json:
        print(json.dumps(_clean(report), ensure_ascii=False, separators=(",", ":"), default=str))
    else:
        sys.stdout.write(render(report, show_all=args.all))
    return 0


if __name__ == "__main__":
    sys.exit(main())
