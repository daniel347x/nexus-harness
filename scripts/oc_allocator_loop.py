"""The allocator's measured rule loop, queue bridge and local record.

Contract: UnitSpec [ap:1J8RYL] rev 1, G1. This fast-path module uses only the
standard library. Statements and every external action go through oc.sh.
LANGUAGE belongs to the compiler; fixtures may supply its compiled copy.
"""
from __future__ import annotations

import argparse
import calendar
import copy
import fcntl
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import sqlite3


from published_source import stable_entry
from allocator_stability.frozen import canonical, canonical_key, digest, jsonable, load


ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = stable_entry("scripts/oc.sh", origin=__file__)
UNIT_DIR = Path.home() / ".config" / "systemd" / "user"
SPEND_OVERLAP_SECONDS = 2 * 3600
# One spawned allocator effect reaches its own first instruction after Popen returns; its witness is
# recorded only once that settle has elapsed, bounded far below any launcher timeout.
SPAWN_SETTLE_SECONDS = 0.35
SPAWN_SETTLE_MILLISECONDS = 5


class _TimedInputs(dict):
    """Reader bytes plus out-of-band diagnostics, like PlanAnswer.timings."""

    def __init__(self, *args, timings=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.timings = {} if timings is None else timings


def _timed(timings, name, reader, *args, **kwargs):
    """Measure wall time only; nested and concurrent intervals are not additive."""
    started = time.perf_counter()
    try:
        return reader(*args, **kwargs)
    finally:
        timings[name] = time.perf_counter() - started


def _json_key(key):
    """One mapping key as canonical JSON text; a typed pair carries the replay codec's tag."""
    return canonical_key(key)


def _jsonable(value):
    """Data with every typed mapping key tagged as the replay codec writes it to disk."""
    return jsonable(value)


def state_dir():
    return Path(os.environ.get("OC_ALLOCATOR_STATE",
                               "~/.local/state/opencode-companion/allocator")).expanduser()


def read_json(path, default=None):
    try:
        return load(path)
    except FileNotFoundError:
        return copy.deepcopy(default)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(canonical(value) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def initial_state():
    return {"schema": "allocator-state/1", "mode": "dry_run", "acting_on": [],
            "frozen": False, "programs": {}, "pools": {}, "last_allocation": None,
            "last_moment": {}, "chatgpt_edge_anchor": None}


# @beacon[
#   id=oc-allocator-loop@LookLock,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Serialize allocator looks and mode edits with an exclusive fcntl.flock on <state_dir>/lock ($OC_ALLOCATOR_STATE, default ~/.local/state/opencode-companion/allocator): non-blocking in main_run and up to 300 s polling every 0.1 s in main; releases automatically on process death.,
# ]
class LookLock:
    """flock releases on process death; no heartbeat, age or lease."""

    def __init__(self, directory, *, wait=False):
        self.directory, self.wait, self.file = Path(directory), wait, None

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        self.file = (self.directory / "lock").open("a+")
        deadline = time.monotonic() + (300 if self.wait else 0)
        while True:
            try:
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    self.file.close()
                    raise
                time.sleep(0.1)

    def __exit__(self, *_):
        fcntl.flock(self.file, fcntl.LOCK_UN)
        self.file.close()


def language(programs):
    if programs.get("language") is not None:
        return programs["language"]
    return importlib.import_module("oc_allocator_compile").LANGUAGE


def defaults(programs):
    return language(programs)["defaults"]


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def epoch(value):
    if value is None or number(value):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def dated(window):
    return importlib.import_module("allocator_windows").has_paced_line(window)


def scoped_window(window):
    return window.get("scope", "account") != "account"


def window_scope_matches(window, seat):
    return importlib.import_module("oc_allocator_price").window_scope_matches(window, seat)


def window_stale(window, now):
    return importlib.import_module("oc_allocator_price").window_stale(window, now)


def independent_call(p, call):
    """Use the existing overhead and eta classification, never a new role table."""
    role = str(call.get("role") or "").replace("-", " ").replace("_", " ").casefold()
    ladder = next((name for name, block in p["ladders"].items() if role in
                   {str(r).replace("-", " ").replace("_", " ").casefold()
                    for r in block.get("roles", [])}), None)
    if ladder is None:
        return False, False
    option = next((o for o in p.get("options", []) if
                   o["audit_level"] == p["current"].get("audit_level")), {})
    return (p.get("overhead_seat_hours_per_hour", {}).get(ladder, 0) > 0 and
            option.get("eta", {}).get(ladder, 0) == 0), True


# @beacon[
#   id=oc-allocator-loop@period_start,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Finds the current dated allowance's start from its width and the recorded expired reset; old spend and elapsed time never enter the next allowance.,
# ]
def period_start(window, now, previous_reset=None):
    """Use known allowance boundaries, including a reset when width is absent."""
    starts = []
    if dated(window):
        width = window.get("seconds")
        if number(width) and width > 0:
            starts.append(window["resets_at"] - width)
        if (number(previous_reset) and previous_reset <= now and
                previous_reset < window["resets_at"]):
            starts.append(previous_reset)
    return max(starts, default=None)


def window_seconds(window, state, now):
    """Keep reported widths, else derive a dated period from known boundaries."""
    width = window.get("seconds")
    if number(width) and width > 0:
        return width
    if not dated(window):
        return width
    reset = window["resets_at"]
    previous = [saved.get(field, {}).get(window["id"])
                for saved in state.get("programs", {}).values()
                for field in ("credit_resets", "credit_period_starts")]
    previous = [at for at in previous if number(at) and at <= now and at < reset]
    if previous:
        return reset - max(previous)
    period = window.get("period") or window.get("kind")
    if period in {"daily", "weekly"}:
        return {"daily": 86400, "weekly": 7 * 86400}[period]
    if period == "monthly":
        end = datetime.fromtimestamp(reset, timezone.utc)
        year, month = (end.year, end.month - 1) if end.month > 1 else (end.year - 1, 12)
        start = end.replace(year=year, month=month,
                            day=min(end.day, calendar.monthrange(year, month)[1]))
        return reset - start.timestamp()
    return width


def reserve(window, now):
    return float(window.get("reserve_per_day") or 0) * max(
        0, (window.get("resets_at") or now) - now) / 86400


def line_rate(window, now, aim):
    if window_stale(window, now) or not dated(window) or not number(window.get("limit")) or not number(window.get("used")):
        return None
    hours = (window["resets_at"] - now) / 3600
    return ((aim * window["limit"] - window["used"] - reserve(window, now)) / hours
            if hours > 0 else None)


def paced_room(window, end, now, aim):
    """Cumulative native room, with each reset beginning a fresh allowance."""
    if window_stale(window, now) or not dated(window) or not number(window.get("limit")) or not number(window.get("used")):
        return None
    reset = window["resets_at"]
    if reset <= now:
        return None                     # A stale old period is not a fresh allowance.
    duration = window.get("seconds")
    before = max(0, aim * window["limit"] - window["used"] - reserve(window, now))
    if end <= reset:
        return before * max(0, end - now) / (reset - now)
    if not duration or duration <= 0:
        return before
    fresh_rate = max(0, aim * window["limit"] -
                     float(window.get("reserve_per_day") or 0) * duration / 86400) / duration
    return before + fresh_rate * (end - reset)


# @beacon[
#   id=oc-allocator-loop@chatgpt_same_plan_priors,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prices unused ChatGPT work cells from personal on the same plan and model; exact-seat transfers are priors and nearest-level fallbacks stay unmeasured with source identities while ledger history is untouched, and every native price key is the typed (seat, ladder) pair with no packed text key read.,
# ]
def chatgpt_same_plan_priors(prices, windows, programs=None):
    """Supply labelled work-account prices, never measured work-account history.

    Prefer the identical seat. Missing thinking levels borrow the nearest level
    at or above them, then the nearest below, and remain unmeasured. No source
    anywhere stays null and explicit; this function does not invent a zero.
    Every native price key is the typed ``(seat, ladder)`` pair, never packed text.
    """
    result = copy.deepcopy(prices)
    work_windows = {w["id"]: w["id"].replace("chatgpt:work/", "chatgpt:personal/", 1)
                    for w in windows if w.get("account") == "chatgpt:work"}
    if not work_windows or not any(w.get("account") == "chatgpt:personal" for w in windows):
        return result
    levels = ("minimal", "low", "medium", "high", "xhigh", "max")
    def nearest(requested, seats):
        if requested in seats:
            return requested
        model, _, level = requested.partition("@")
        if level not in levels:
            return None
        rank = levels.index(level)
        candidates = [s for s in seats if s.partition("@")[0] == model and s.partition("@")[2] in levels]
        return min(candidates, key=lambda s: (
            levels.index(s.partition("@")[2]) < rank,
            abs(levels.index(s.partition("@")[2]) - rank), s), default=None)
    def prior_label(label, same_seat):
        return "prior" if same_seat and label in {"measured", "prior"} else "unmeasured"
    requested = {key[0] for p in result.get("programs", {}).values()
                 for key in p.get("prices", {})}
    for p in (programs or {}).get("programs", []):
        requested.update(s["seat"] for b in list(p["ladders"].values()) +
                         list(p.get("role_overrides", {}).values()) for s in b.get("seats", []))
    rows = result.get("rates", {}).get("rows", [])
    sources = [r for r in rows if r.get("pool") == "chatgpt:personal" and
               number(r.get("pool_units", {}).get("pooled_mean", {}).get("value"))]
    requested.update(r["seat"] for r in sources)
    groups = {}
    for row in sources:
        groups.setdefault(tuple(row.get(k) for k in ("role", "band", "unit", "window")), []).append(row)
    for seat in sorted(requested):
        for identity, candidates in groups.items():
            if any(r.get("pool") == "chatgpt:work" and r.get("seat") == seat and
                   tuple(r.get(k) for k in ("role", "band", "unit", "window")) == identity and
                   number(r.get("pool_units", {}).get("pooled_mean", {}).get("value")) for r in rows):
                continue
            source_seat = nearest(seat, {r["seat"] for r in candidates})
            for source in candidates if source_seat else ():
                if source["seat"] != source_seat:
                    continue
                row = copy.deepcopy(source)
                row.update(pool="chatgpt:work", seat=seat, level=seat.partition("@")[2],
                           prior_from="chatgpt:personal", prior_source_seat=source_seat,
                           calls=0, sessions=0, seat_hours=0)
                row["label"] = prior_label(source.get("label", "prior"), seat == source_seat)
                for figure in row.get("pool_units", {}).values():
                    if isinstance(figure, dict) and "label" in figure:
                        figure["label"] = prior_label(figure["label"], seat == source_seat)
                rows.append(row)
    for key, p in result.get("programs", {}).items():
        cells = p.get("prices", {})
        multipliers = {r["pool"]: r["m"] for r in result.get("multipliers", {}).get("rows", [])
                       if r.get("program") == key}
        source_m, target_m = multipliers.get("chatgpt:personal", 1), multipliers.get("chatgpt:work", 1)
        scale = target_m / source_m if source_m else 1
        transfers, missing = [], []
        for (seat, ladder), target in cells.items():
            for wid, source_wid in work_windows.items():
                if number(target.get(wid, {}).get("mean")):
                    continue
                candidates = {}
                for (cand_seat, cand_ladder), value in cells.items():
                    if cand_ladder == ladder and number(value.get(source_wid, {}).get("mean")):
                        candidates[cand_seat] = value[source_wid]
                source_seat = nearest(seat, candidates)
                if not source_seat:
                    if wid in target:
                        missing.append(f"{seat}|{ladder}")
                    continue
                source = candidates[source_seat]
                target[wid] = {**copy.deepcopy(source), "mean": source["mean"] * scale,
                               "p90": source["p90"] * scale if number(source.get("p90")) else source["mean"] * scale,
                               "label": prior_label(source.get("label"), source_seat == seat),
                               "prior_from": source_wid, "prior_source_seat": source_seat,
                               "basis": f"same-plan prior from {source_wid}, {source_seat}; no own-account fit"}
                transfers.append(f"{seat}|{ladder} from {source_seat}")
        notes = p.setdefault("notes", [])
        for text in (
                f"chatgpt:work uses personal's same-plan prior for {len(transfers)} native price cells; "
                "source seat, thinking level and weakest label stay on each cell; no historical calls are relabelled"
                if transfers else None,
                "chatgpt:work remains unmeasured with no same-model rate: " + ", ".join(missing) if missing else None):
            if text and text not in notes:
                notes.append(text)
    return result


# @beacon[
#   id=oc-allocator-loop@build_problem,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Joins native prices and raw flights then applies demand once per adapted copy before standing costs; absent sections preserve bytes and capped standing bookings remain intact, and native price cells are keyed by the typed (seat, ladder) pair.,
# ]
def build_problem(windows, programs, prices, state, now):
    """The cross-gate join of §6.6; inputs are never mutated.

    prices.programs[key] carries the §6.6 pricing fields. spend, commitments and
    in-flight totals are native-unit maps, not sums of unlike windows.
    Native price cells are keyed by the typed ``(seat, ladder)`` pair; no packed
    text key is read.
    Parent-point rates multiply by the declared child-points-per-parent-point
    ratio; target-native rates are not converted again. Unknown conversions
    leave child point prices unmeasured, not copied from the parent allowance.
    Landing ranges come unchanged from line A's attach_pace reader.
    Missing dated widths use known resets or the reported calendar period, not
    a guessed fixed thirty-day month.
    Timestamped credit spend is allowance-local; cap debits retain all selected
    attributed calls without changing the existing whole-program cap semantics.
    Calls with no program remain pool use, never a root-less entry's debit.
    Observed workers are saved separately from the serving line cap.
    Work-account prices may use labelled same-plan priors from personal.
    A known list price fills a missing native cell with the existing prior
    spread, visibly unmeasured. Missing prices never remove an admitted seat.
    Candidate price gaps carry identities for the cockpit's selected-fleet
    count; an unknown in-flight count is one fleet fact, not a per-program fact.
    Demand adapts only this call's copies, after raw flights and before standing
    costs, so commitments and every reader share the same applied figures.
    """
    prices = chatgpt_same_plan_priors(prices, windows, programs)
    cfg = defaults(programs)
    read_lands = importlib.import_module("allocator_status")._lands
    adapted = []
    for source in windows:
        w = copy.deepcopy(source)
        if w.get("pool") == "openrouter" and str(w.get("source_id", "")).startswith("balance:"):
            continue                    # The prepaid display is not a second cash-day allowance.
        for old, new in (("size", "limit"), ("reset", "resets_at"), ("width", "seconds")):
            if new not in w:
                w[new] = w.pop(old, None)
            else:
                w.pop(old, None)
        w["resets_at"] = epoch(w.get("resets_at"))
        w["kind"] = w.get("source_kind", w.get("kind"))
        if w.get("source_id") == "cash_day" or w["kind"] == "cash":
            w["kind"] = "cash_day"
        if w.get("unit") == "percent":
            w["unit"] = "points"
        w["seconds"] = window_seconds(w, state, now)
        wallets = programs.get("pools", {}).get("wallets")
        if w.get("enabled") is False or (w.get("kind") == "wallet" and
                                         not (wallets is True or wallets == "on")):
            continue
        # Claude extra usage never creates another planned allowance.
        if w.get("kind") == "wallet" and w.get("pool") == "claude":
            continue
        w["lands"] = read_lands({
            **w, "size": w.get("limit"), "reset": w["resets_at"],
            "kind": "cash" if w["kind"] == "cash_day" else w["kind"],
            "period": "daily" if w["kind"] == "cash_day" else w.get("period"),
        }, now)
        if w.get("conversion"):
            conv = w["conversion"]
            if "parent" in conv:
                conv["to"] = conv.pop("parent")
            elif "to" not in conv and "window" in conv:
                conv["to"] = conv.pop("window")
            w["conversion"] = conv
        w["in_flight_p90"] = prices.get("in_flight_p90", {}).get(w["id"], w.get("in_flight_p90", 0))
        w["committed_p90"] = prices.get("committed_p90", {}).get(w["id"], w.get("committed_p90", 0))
        adapted.append(w)
    adapted.sort(key=lambda w: w["id"])
    edges = {float(now), now + programs.get("horizon_hours", 168) * 3600}
    edges.update(now + h * 3600 for h in cfg["period_grid_hours"]
                 if 0 < h < programs.get("horizon_hours", 168))
    horizon_end = max(edges)
    for w in adapted:
        reset, width = w.get("resets_at"), w.get("seconds")
        while number(reset) and now < reset < horizon_end:
            edges.add(reset)
            if not dated(w) or not width or width <= 0:
                break
            reset += width
    edges = sorted(edges)
    periods = [{"start": a, "end": b} for a, b in zip(edges, edges[1:])]
    for w in adapted:
        w["paced_room"] = [paced_room(w, p["end"], now, cfg["aim"]) for p in periods]
    rows = []
    for compiled in sorted(programs.get("programs", []),
                           key=lambda p: (p["queue_place"], p["key"])):
        p = copy.deepcopy(compiled)
        saved = state.get("programs", {}).get(p["key"], {})
        measured = prices.get("programs", {}).get(p["key"], {})
        p.setdefault("notes", []).extend(note for note in measured.get("notes", [])
                                         if note not in p.get("notes", []))
        native_prices = copy.deepcopy(measured.get("prices", {}))
        multipliers = {r["pool"]: r["m"] for r in prices.get("multipliers", {}).get("rows", [])
                       if r.get("program") == p.get("program")}
        for ladder, block in p["ladders"].items():
            for seat in block.get("seats", []):
                target = native_prices.setdefault((seat["seat"], ladder), {})
                for w in adapted:
                    if not window_scope_matches(w, seat["seat"]):
                        continue
                    donors = [r for r in prices.get("rates", {}).get("rows", []) if
                              r["seat"] == seat["seat"] and r["role"] in block.get("roles", []) and
                              r["pool"] == w["account"] and r["unit"] == w["unit"] and
                              r["pool_units"]["pooled_mean"]["value"] is not None]
                    if not donors or w["id"] in target and (
                            w["account"] != "chatgpt:work" or number(target[w["id"]].get("mean"))):
                        continue
                    conversion = w.get("conversion") or {}
                    direct = [r for r in donors if r.get("window") in
                              (w["id"], w["id"].rsplit("/", 1)[-1])]
                    parent = [r for r in donors if conversion.get("to") and r.get("window") in
                              (conversion["to"], conversion["to"].rsplit("/", 1)[-1])]
                    donors = direct or parent or [r for r in donors if not r.get("window")]
                    if not donors:
                        continue
                    converted = conversion.get("to") and conversion.get("ratio")
                    if w["unit"] == "points" and not direct and not converted and (
                            w.get("kind") == "rolling_5h" or w.get("scope", "account") != "account"):
                        target[w["id"]] = {"mean": None, "p90": None, "label": "unmeasured",
                                           "basis": "No target-native rate or declared point conversion"}
                        continue
                    weights = [max(0, r["weighted_seat_hours"]) for r in donors]
                    denominator = sum(weights)
                    mean = (sum(r["pool_units"]["pooled_mean"]["value"] * weight
                                for r, weight in zip(donors, weights)) / denominator if denominator else
                            donors[0]["pool_units"]["pooled_mean"]["value"])
                    if converted and not direct:
                        mean *= conversion["ratio"]
                    mean *= multipliers.get(w["account"], 1)
                    labels = ["prior", *(r["pool_units"]["pooled_mean"].get("label", "unmeasured")
                                         for r in donors)]
                    label = min(labels, key={"unmeasured": 0, "prior": 1, "measured": 2}.get)
                    target[w["id"]] = {"mean": mean, "p90": mean, "label": label,
                                       "basis": "Stage 1 native mean; no measured rate variance"}
        evaluator = importlib.import_module("oc_allocator_price")
        context = {**prices.get("context", {}), "rates": prices.get("rates", {}),
                   "multipliers": {(p.get("key"), account): value for account, value in multipliers.items()}}
        # Existing finite cells, including priors and explicit zeros, are exact
        # edit boundaries. Only missing applicable native cells are bootstrapped.
        blocks = [(name, block) for name, block in p["ladders"].items()]
        blocks.extend((block["ladder"], {**block, "roles": [role]})
                      for role, block in p.get("role_overrides", {}).items())
        for ladder, block in blocks:
            for seat in block.get("seats", []):
                target = native_prices.setdefault((seat["seat"], ladder), {})
                routes = {r.get("pool") for r in seat.get("routes", [])}
                for w in adapted:
                    if (routes and not routes & {w["pool"], w["account"]} or
                            not window_scope_matches(w, seat["seat"]) or
                            number(target.get(w["id"], {}).get("mean"))):
                        continue
                    role = next(iter(block.get("roles", [])), ladder)
                    cell = evaluator._rate(seat["seat"], role, ladder, w, p, context)
                    if number(cell["mean"]):
                        target[w["id"]] = {
                            "mean": cell["mean"],
                            "p90": cell["p90"] if number(cell["p90"]) else evaluator._prior_p90(cell["mean"]),
                            "label": evaluator.weakest(cell["label"], "prior"),
                            "basis": cell["fallback"] or "Stage 1 native rate"}
                applicable = [w for w in adapted if (not routes or routes & {w["pool"], w["account"]})
                              and window_scope_matches(w, seat["seat"])]
                if applicable and not any(number(target.get(w["id"], {}).get("mean")) for w in applicable):
                    note = f"Unpriced seat: {p['key']} | {ladder} | {seat['seat']}"
                    if note not in p.setdefault("notes", []):
                        p["notes"].append(note)
        p.update(state=saved.get("state", "queued"),
                 current={k: copy.deepcopy(saved.get(k)) for k in
                          ("lines", "observed_lines", "seats", "role_seats", "audit_level", "logins",
                           "since", "last_steer_at")},
                 credit_hours=copy.deepcopy(saved.get("credit_hours", {})),
                 multiplier=copy.deepcopy(measured.get("multiplier", multipliers)),
                 backlog_line_hours=measured.get("backlog_line_hours"),
                 overhead_seat_hours_per_hour=copy.deepcopy(measured.get(
                     "overhead_seat_hours_per_hour",
                     {name: 1.0 for name, block in p["ladders"].items()
                      if any(str(role).casefold() == "conductor" for role in block.get("roles", []))})),
                 options=copy.deepcopy(measured.get("options", [])),
                 prices=native_prices,
                  speed=copy.deepcopy(measured.get("speed", {})))
        if "sensitive" in saved:
            p["current"]["sensitive"] = copy.deepcopy(saved["sensitive"])
        p["speed"] = {key: (value.get("value") if isinstance(value, dict) else value)
                      for key, value in p["speed"].items()}
        p["speed"] = {key: value if number(value) else 1.0 for key, value in p["speed"].items()}
        p["program"] = saved.get("started_root") or p.get("program")
        p["current"]["lines"] = saved.get("lines", 0)
        p["current"]["seats"] = copy.deepcopy(saved.get("seats", {}))
        p["current"]["role_seats"] = copy.deepcopy(saved.get("role_seats") or {})
        p["current"]["logins"] = copy.deepcopy(saved.get("logins") or {})
        p["current"]["final_audit"] = saved.get("final_audit", p.get("final_audit", False))
        p["measured_spend"], p["cap_debits"], p["overhead_spend"], p["overhead_seats"] = {}, {}, {}, {}
        unclassified = 0
        for call in prices.get("priced_cells", []):
            if p.get("program") is None or call.get("program") != p["program"]:
                continue
            if not number(call.get("cost")):
                continue
            independent, classified = independent_call(p, call)
            unclassified += not classified
            for w in adapted:
                if dated(w) and call["pool"] == w["account"] and call["unit"] == w["unit"]:
                    wid = w["id"]
                    p["cap_debits"][wid] = p["cap_debits"].get(wid, 0) + call["cost"]
                    start = period_start(w, now, saved.get("credit_resets", {}).get(wid))
                    if start is None:
                        start = saved.get("credit_period_starts", {}).get(wid)
                    # A selected call inside this look's overlap scan is this look's debit even when it
                    # predates the window's current period start: the overlap re-read exists for exactly that.
                    if (start is None or not number(call.get("timestamp")) or call["timestamp"] >= start
                            or call["timestamp"] >= now - SPEND_OVERLAP_SECONDS):
                        p["measured_spend"][wid] = p["measured_spend"].get(wid, 0) + call["cost"]
                        if independent:
                            p["overhead_spend"][wid] = p["overhead_spend"].get(wid, 0) + call["cost"]
                            p["overhead_seats"].setdefault(wid, [])
                            seat = call.get("seat") or "unmeasured Conductor seat"
                            if seat not in p["overhead_seats"][wid]:
                                p["overhead_seats"][wid].append(seat)
        if unclassified:
            p.setdefault("notes", []).append(
                f"{unclassified} priced calls have unclassified roles; they remain line-scaling spend")
        for cost in (prices.get("costs", {}).get("rows", []) if "priced_cells" not in prices else []):
            if p.get("program") is None or cost.get("program") != p["program"]:
                continue
            cell = cost["pool_units"]
            if cell.get("label") != "measured" or not number(cell.get("value")):
                continue
            for w in adapted:
                if dated(w) and cost["pool"] == w["account"] and cost["unit"] == w["unit"]:
                    p["measured_spend"][w["id"]] = p["measured_spend"].get(w["id"], 0) + cell["value"]
                    p["cap_debits"][w["id"]] = p["cap_debits"].get(w["id"], 0) + cell["value"]
        for ladder, block in p["ladders"].items():
            if not block.get("seats"):
                continue
            baseline = block["seats"][0]["seat"]
            for pair in prices.get("speed", {}).get("pairs", []):
                if pair["role"] not in block.get("roles", []):
                    continue
                left, right, ratio = pair["left"]["seat"], pair["right"]["seat"], pair["right_over_left_call_ratio"]
                if baseline == left and ratio:
                    p["speed"].setdefault(right, ratio)
                elif baseline == right and ratio:
                    p["speed"].setdefault(left, 1 / ratio)
        p["rule"] = copy.deepcopy(saved.get("rule", {}))
        p["wait"] = copy.deepcopy(saved.get("wait"))
        if saved.get("core_paused"):        # only a paused program carries the fact: base bytes stay clean
            p["core_paused"] = True
        if saved.get("core_unknown"):
            p["core_unknown"] = True
        p["committed_p90"] = copy.deepcopy(measured.get("committed_p90", {}))
        if "running_accounts" in saved:
            p["running_accounts"] = sorted({w["account"] for w in adapted if
                                            set(saved["running_accounts"]) & {w["account"], w["pool"]}})
        p["pinned_until"] = saved.get("pinned_until")
        p["pinned_allocation"] = copy.deepcopy(saved.get("pinned_allocation"))
        rows.append(p)
    # The commitment join is here too: current period-zero work and the
    # observed legs still landing are different native-unit commitments.
    # A missing or unmeasured cell is explicit, never a reason to pause.
    period_hours = (periods[0]["end"] - now) / 3600
    flying, unknown_flights = {}, set()
    by_root = {root: p for p in rows for root in (p["key"], p.get("program")) if root}
    for session in prices.get("running", {}).get("sessions", []):
        p = by_root.get(session.get("program"))
        seat = observed_seat(session)
        if p is None or seat is None:
            unknown_flights.add(session.get("sid"))
            continue
        role = str(session.get("seat_role") or session.get("role") or "").replace("-", " ").replace("_", " ").casefold()
        ladder = next((name for name, block in p["ladders"].items() if role in
                       {str(r).replace("-", " ").replace("_", " ").casefold() for r in block.get("roles", [])}), None)
        if ladder is None:
            unknown_flights.add(session.get("sid"))
            continue
        for w in adapted:
            if (session.get("pool") not in {w["account"], w["pool"]} or
                    not window_scope_matches(w, seat["seat"])):
                continue
            cell = (p.get("prices") or {}).get((seat["seat"], ladder), {}).get(w["id"])
            if cell is None or cell.get("label") == "unmeasured" or not number(cell.get("mean")):
                unknown_flights.add(session.get("sid"))
                continue
            remaining = prices.get("remaining_hours")
            if not number(remaining):
                unknown_flights.add(session.get("sid"))
                continue
            high = cell["p90"] if number(cell.get("p90")) else cell["mean"]
            flying.setdefault((p["key"], w["id"]), []).append((cell["mean"] * remaining, high * remaining))
    for p in rows:
        if "demand" in p:
            importlib.import_module("oc_allocator_demand").adapt(
                p, prices.get("demand", {}).get(p["key"]), now=now,
                first_period_hours=period_hours, windows=adapted)
    current_costs = {p["key"]: cost_profile(p, p["current"], adapted, period_hours, trusted=True)
                     for p in rows if p["state"] in {"running", "planned_running"}}
    for w in adapted:
        for field, parts in (
                ("committed_p90", [costs[w["id"]] for costs in current_costs.values() if w["id"] in costs]),
                ("in_flight_p90", [members for (_key, wid), members in flying.items() if wid == w["id"]])):
            if field in prices:
                w[field + "_label"] = prices.get(field + "_label", "prior")
                continue
            pairs = [(sum(mu for mu, _ in group), combined_p90(group, 0.5)) for group in parts]
            w[field] = combined_p90(pairs, 0.25) if pairs else 0
            w[field + "_label"] = "prior" if pairs else "unmeasured"
    for p in rows:
        if "committed_p90" not in prices:
            p["committed_p90"] = {wid: combined_p90(parts, 0.5)
                                   for wid, parts in current_costs.get(p["key"], {}).items()}
    if unknown_flights and rows:
        rows[0].setdefault("notes", []).append(
            f"Fleet: {len(unknown_flights)} running seats have an unmeasured in-flight commitment; nothing pauses for that")
    problem = {"schema": "seat-allocation-problem/2", "now": now, "seed": programs.get("seed", 1),
            "horizon_hours": programs.get("horizon_hours", 168), "periods": periods,
            "windows": adapted, "programs": rows,
            "seat_caps": copy.deepcopy(programs.get("seat_caps", {})),
            "kappa_line_hours": cfg["kappa_line_hours"],
            "language": copy.deepcopy(language(programs)),
            "rules": copy.deepcopy(programs.get("rules", {}))}
    book_seat_caps(problem, prices)
    return problem


# @beacon[
#   id=oc-allocator-loop@update_credits,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Accrues account-only total and line-scaling credits; scoped pace creates no second bucket and every account reset discards both balances and their line-change baselines.,
# ]
def update_credits(problem, state, spend, *, since):
    """Keep all-spend credit and a parallel throttle-only line-scaling bucket."""
    now, cfg = problem["now"], problem["language"]["defaults"]
    for p in problem["programs"]:
        saved = state["programs"].setdefault(p["key"], {})
        units = saved.setdefault("credit_units", {})
        hours = saved.setdefault("credit_hours", {})
        rates = saved.setdefault("credit_rates", {})
        resets = saved.setdefault("credit_resets", {})
        starts = saved.setdefault("credit_period_starts", {})
        accruing = saved.get("state", p["state"]) in {"running", "paused", "planned_running"}
        for w in problem["windows"]:
            if scoped_window(w) or w["account"] not in program_accounts(p, problem["windows"]):
                continue
            rate = line_rate(w, now, cfg["aim"])
            if rate is None:
                continue
            wid = w["id"]
            pace = p["share"] * max(0, rate)
            previous_reset = resets.get(wid)
            start = period_start(w, now, previous_reset)
            if start is None:
                start = starts.get(wid)
            else:
                starts[wid] = start
            dt = max(0, now - max(since, start if start is not None else since)) / 3600
            old = units.get(wid, hours.get(wid, 0) * rates.get(wid, pace))
            if not accruing:
                old = 0
            changed_period = (previous_reset is not None and previous_reset != w["resets_at"] and
                              previous_reset <= now)
            if changed_period:
                old = 0                  # Expired room is not banked into the new allowance.
                saved.setdefault("credit_at_last_change", {})[wid] = 0
                saved.setdefault("line_credit_at_last_change", {})[wid] = 0
                saved.setdefault("overhead_seats", {}).pop(wid, None)
            amount = spend.get(p["key"], p.get("measured_spend", {})).get(wid, 0)
            if isinstance(amount, dict):
                amount = amount.get("value") if amount.get("label") == "measured" else 0
            amount = amount if number(amount) else 0
            extra = (0 if changed_period else saved.get("extras", {}).get(wid, 0) +
                     saved.get("extras_rates", {}).get(wid, 0) * dt)
            refill = pace * dt + extra if accruing else 0
            line_units = saved.setdefault("line_credit_units", {})
            line_old = line_units.get(wid, old)
            if changed_period or not accruing:
                line_old = 0
            overhead = p.get("overhead_spend", {}).get(wid, 0)
            line_units[wid] = min(cfg["credit_hours"] * pace, line_old + refill - amount + overhead)
            saved.setdefault("line_credit_hours", {})[wid] = line_units[wid] / pace if pace > 0 else 0
            seats = saved.setdefault("overhead_seats", {}).setdefault(wid, [])
            for seat in p.get("overhead_seats", {}).get(wid, []):
                if seat not in seats:
                    seats.append(seat)
            units[wid] = min(cfg["credit_hours"] * pace, old + refill - amount)
            hours[wid] = units[wid] / pace if pace > 0 else 0
            rates[wid], resets[wid] = pace, w["resets_at"]
        saved["extras"] = {}


# @beacon[
#   id=oc-allocator-loop@initialize_line_credit,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reconstructs the first line-scaling throttle balance once from B's current-allowance priced cells; failed program reads start a warned baseline without changing total credit or caps.,
# ]
def initialize_line_credit(problem, state, history, cells=None):
    """Migrate only the throttle; historical Conductor debt is not line debt."""
    pending = [p for p in problem["programs"] if p.get("overhead_seat_hours_per_hour") and
               not state["programs"][p["key"]].get("line_credit_initialized")]
    since = state.get("last_look_at", problem["now"])
    for p in pending:
        saved = state["programs"][p["key"]]
        windows = [w for w in problem["windows"] if dated(w) and w["id"] in saved.get("credit_hours", {})]
        starts = {w["id"]: period_start(w, problem["now"], saved.get("credit_resets", {}).get(w["id"]))
                  for w in windows}
        starts = {wid: at for wid, at in starts.items() if number(at)}
        try:
            source = cells
            if source is None and starts:
                source = read_priced_history(min(starts.values()), since)
            source = [c for c in source or [] if p.get("program") and c.get("program") == p["program"]]
            changes = [a["at"] for a in history if a.get("key") == p["key"] and
                       a.get("kind") == "steer" and a.get("before", {}).get("lines") !=
                       a.get("after", {}).get("lines") and
                       a.get("receipt", {}).get("delivery_state") != "not sent"]
            changed = max(changes, default=saved.get("line_change_at", -math.inf))
            unclassified = sum(not independent_call(p, c)[1] for c in source)
            if unclassified:
                p.setdefault("notes", []).append(
                    f"{unclassified} historical priced calls have unclassified roles; they remain line-scaling spend")
            for w in windows:
                wid = w["id"]
                overhead = [c for c in source if c.get("pool") == w["account"] and c.get("unit") == w["unit"]
                            and number(c.get("cost")) and number(c.get("timestamp")) and
                            c["timestamp"] >= starts.get(wid, math.inf) and independent_call(p, c)[0]]
                rate = saved.get("credit_rates", {}).get(wid, 0)
                total = saved.get("credit_units", {}).get(wid, saved["credit_hours"][wid] * rate)
                saved.setdefault("line_credit_units", {})[wid] = min(
                    problem["language"]["defaults"]["credit_hours"] * rate,
                    total + sum(c["cost"] for c in overhead))
                saved.setdefault("line_credit_hours", {})[wid] = (
                    saved["line_credit_units"][wid] / rate if rate else saved["credit_hours"][wid])
                baseline = saved.get("credit_at_last_change", {}).get(wid, 0)
                saved.setdefault("line_credit_at_last_change", {})[wid] = min(
                    problem["language"]["defaults"]["credit_hours"],
                    baseline + sum(c["cost"] for c in overhead if c["timestamp"] <= changed) / rate
                    if rate else baseline)
                saved.setdefault("overhead_seats", {})[wid] = sorted(
                    {c.get("seat") or "unmeasured Conductor seat" for c in overhead})
        except (OSError, ValueError, RuntimeError) as exc:
            saved["line_credit_units"] = copy.deepcopy(saved.get("credit_units", {}))
            saved["line_credit_hours"] = copy.deepcopy(saved.get("credit_hours", {}))
            saved["line_credit_at_last_change"] = copy.deepcopy(saved.get("credit_hours", {}))
            p.setdefault("notes", []).append(
                f"Conductor spend reconstruction failed: {exc}; its throttle baseline starts now, total credit is unchanged")
        saved["line_credit_initialized"] = True


def read_priced_history(since, until):
    """Use B's existing read-only priced-cell seam, bounded to this allowance."""
    import sqlite3
    from contextlib import closing
    telemetry = importlib.import_module("allocator_telemetry")
    try:
        with closing(sqlite3.connect(Path(os.environ.get("OC_USAGE_DB", str(telemetry.DEFAULT_DB))).expanduser(
                ).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            fits = telemetry._pool_fits(telemetry.quota_fits(db, until - 14 * 86400, until))
            return telemetry._priced(telemetry._rows(db, since, until), fits)
    except sqlite3.Error as exc:
        raise RuntimeError(str(exc)) from exc


def program_accounts(p, windows):
    routes = {route.get("pool") for block in list(p.get("ladders", {}).values()) +
              list(p.get("role_overrides", {}).values()) for seat in block.get("seats", [])
              for route in seat.get("routes", [])}
    return {w["account"] for w in windows if routes & {w["pool"], w["account"]}}


# @beacon[
#   id=oc-allocator-loop@active_accounts,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Resolves observed accounts and selected-seat login facts for hysteresis and watch; admitted alternatives and retired ladder keys never become active accounts.,
# ]
def active_accounts(p, windows):
    """Resolve actual account and login facts, ignoring unknown historical ladders."""
    observed = set(p.get("running_accounts", []))
    accounts = {account for account in observed if ":" in account}
    accounts.update(w["account"] for w in windows if observed & {w["pool"], w["account"]})
    current = p.get("current", {})
    groups = [(name, chosen, None) for name, chosen in current.get("seats", {}).items()]
    groups += [(p["role_overrides"][role]["ladder"], chosen, p["role_overrides"][role])
               for role, chosen in (current.get("role_seats") or {}).items()
               if role in p.get("role_overrides", {})]
    for ladder, chosen, block in groups:
        if block is None and ladder not in p.get("ladders", {}):
            continue
        for assigned in chosen if isinstance(chosen, list) else [chosen]:
            routes = [s for s in routes_for(p, ladder, windows, block)
                      if s["seat"] == assigned.get("seat")]
            explicit = assigned.get("account")
            if explicit:
                accounts.add(explicit)
                continue
            candidates = set()
            for route in routes:
                account = route.get("account")
                if not account:
                    continue
                pool = account.split(":")[0]
                login = current.get("logins", {}).get(pool)
                if login:
                    if ":" not in account or account == f"{pool}:{login}":
                        candidates.add(f"{pool}:{login}")
                elif ":" in account:
                    candidates.add(account)
            if len(candidates) == 1:
                accounts.update(candidates)
    return accounts


def window_ahead(w, now, aim):
    width = w.get("seconds")
    if window_stale(w, now) or not dated(w) or not width or width <= 0 or w.get("basis") != "measured":
        return None
    used = w.get("used")
    if not number(used) or not number(w.get("limit")) or w["limit"] <= 0:
        return None
    elapsed = min(width, max(0, now - (w["resets_at"] - width)))
    hourly = aim * w["limit"] / (width / 3600)
    return (used - aim * w["limit"] * elapsed / width) / hourly


# @beacon[
#   id=oc-allocator-loop@landing,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads line A's landing range only for a current meter; stale forecasts stay unmeasured and projections never trigger a pause.,
# ]
def landing(w, now):
    """Read the current adapted range, never reinterpret an old meter's pace."""
    return None if window_stale(w, now) else w.get("lands")


def pool_state(w, now, cfg):
    """Project the POOLS vocabulary only; unfilled remains the rule's own gate."""
    from allocator_status import _window_state
    if window_stale(w, now):
        return "unmeasured"
    percent = (100 * w["used"] / w["limit"] if
               number(w.get("used")) and number(w.get("limit")) and w["limit"] > 0 else None)
    return _window_state({
        **w, "enabled": w.get("enabled", True),
        "period": w.get("period", w.get("kind")), "remaining": w.get("remaining"),
        "percent_used": percent, "lands": landing(w, now), "aim": cfg["aim"],
        "would_hold_new_launches": not dated(w) and percent is not None and percent >= cfg["window_watch"] * 100,
    }) or "unknown"


# @beacon[
#   id=oc-allocator-loop@unfilled,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Decides spare room from attach_pace's six-hour line rather than its hottest endpoint; cash retains its available daily-burn basis without an invented forecast.,
# ]
def unfilled(w, now, threshold):
    """Use attach_pace's six-hour line, not the largest landing endpoint.

    Cash has only the existing daily-burn range, not hourly lookbacks; retain
    that reader's available basis rather than inventing a six-hour forecast.
    """
    if window_stale(w, now):
        return True                     # Unknown warns; an old forecast is not a gate.
    middle = ((w.get("pace") or {}).get("projected_percent_at_reset") or {}).get("h6")
    if w.get("kind") == "cash_day" and not number(middle):
        projected = landing(w, now)
        middle = projected[1] if projected else None
    return number(middle) and middle < threshold * 100


def overrun_seats(p, window, windows, saved):
    """Name current independent seats, falling back only to supplied history."""
    current = {seat["seat"] for ladder, chosen, block, roles in allocation_groups(p, p["current"])
               if any(independent_call(p, {"role": role})[0] for role in roles)
               for seat in (chosen if isinstance(chosen, list) else [chosen])
               if choice_uses_window(p, p["current"], ladder, seat, block, window, windows)}
    return sorted(current or saved.get("overhead_seats", {}).get(window["id"], []))


def _cap_amount(ceiling, limit):
    """Dan's cap as a native amount through the one typed Cap model; None when either side is unreadable."""
    if not number(limit):
        return None
    from engine.alloc.models import cap_limit_amount, parse_cap
    try:
        return cap_limit_amount(parse_cap(ceiling), limit)
    except (ValueError, TypeError):
        return None


# @beacon[
#   id=oc-allocator-loop@apply_rules,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Closes overrun routes rather than programs; ChatGPT turns and throttle use one combined fleet line and reset-local credit while other accounts and every native hard wall keep their rules.,
# ]
def apply_rules(problem, state, *, hard_accounts=None, watch_accounts=None):
    """Close routes before either decider tries the other admitted logins and seats."""
    now, cfg, windows = problem["now"], problem["language"]["defaults"], problem["windows"]
    pools, watch, hard = {}, set(), set()
    fleet = ChatGPTFleet(problem)
    fleet_ahead = fleet.ahead() if fleet.enabled else None
    watch_windows, hard_windows = [], []
    for w in windows:
        aid = w["account"]
        cell = pools.setdefault(aid, {"ahead": [], "unfilled": [], "until": []})
        if window_stale(w, now):
            if dated(w) and not scoped_window(w):
                cell["unfilled"].append(True)
            continue
        if number(w.get("resets_at")):
            cell["until"].append(w["resets_at"])
        ahead = (fleet_ahead if fleet.applies(w) else
                 window_ahead(w, now, cfg["aim"]) if not scoped_window(w) else None)
        if ahead is not None:
            cell["ahead"].append(ahead)
        if dated(w) and not scoped_window(w):
            cell["unfilled"].append(unfilled(w, now, cfg["unfilled"]))
        readable = number(w.get("used")) and number(w.get("limit")) and w["limit"] > 0
        if readable and not dated(w) and w["used"] >= cfg["window_watch"] * w["limit"]:
            if scoped_window(w):
                watch_windows.append(w)
            else:
                watch.add(aid)
        fresh = w.get("basis") == "measured" and (not dated(w) or w["resets_at"] > now)
        if readable and fresh and (w["used"] + w.get("in_flight_p90", 0) +
                                   w.get("committed_p90", 0) + reserve(w, now) >
                                   cfg["hard_cap"] * w["limit"] or
                                   scoped_window(w) and w["used"] >= cfg["hard_cap"] * w["limit"]):
            if scoped_window(w):
                hard_windows.append(w)
            else:
                hard.add(aid)
    turn = set()
    for aid, cell in pools.items():
        old = state["pools"].setdefault(aid, {})
        ahead = max(cell["ahead"], default=None)
        if ahead is not None and ahead > cfg["wait_hours"] and ahead > old.get("ahead_hours_last", 0):
            turn.add(aid)
        old["ahead_hours_last"] = ahead if ahead is not None else old.get("ahead_hours_last", 0)
        old["unfilled_looks"] = old.get("unfilled_looks", 0) + 1 if cell["unfilled"] and all(cell["unfilled"]) else 0
    victims = {}
    for aid in sorted(hard | turn):
        candidates = [p for p in problem["programs"] if p["state"] == "running" and
                      aid in (set(p["running_accounts"]) if "running_accounts" in p else active_accounts(p, windows))]
        # Hard cap removes new commitments, lowest in the queue first.
        if candidates:
            targets = sorted(candidates, key=lambda p: (-p["queue_place"], p["key"]))
            if aid not in hard:
                targets = targets[:1]
            remaining = {w["id"]: w.get("committed_p90", 0) for w in windows if w["account"] == aid}
            for p in targets:
                victims.setdefault(p["key"], {})[aid] = "hard_cap" if aid in hard else "turn"
                for wid, value in p.get("committed_p90", {}).items():
                    if wid in remaining:
                        remaining[wid] = max(0, remaining[wid] - value)
                if aid in hard and all(
                        w["used"] + w.get("in_flight_p90", 0) + remaining[w["id"]] + reserve(w, now) <=
                        cfg["hard_cap"] * w["limit"] for w in windows if
                        w["account"] == aid and number(w.get("used")) and number(w.get("limit"))):
                    break
    for p in problem["programs"]:
        saved = state["programs"].setdefault(p["key"], {})
        credit = saved.get("credit_hours", {})
        baseline = saved.get("credit_at_last_change", {})
        line_credit = saved.get("line_credit_hours", credit)
        line_baseline = saved.get("line_credit_at_last_change", baseline)
        accounts = program_accounts(p, windows)
        lines = saved.get("lines", p["current"]["lines"])
        rule = {"lines": max(1, lines), "watch": sorted(accounts & watch),
                "hard": sorted(accounts & hard), "start_pools": [],
                "binding_windows": [],
                "watch_windows": [w["id"] for w in watch_windows if w["account"] in accounts],
                "hard_windows": [w["id"] for w in hard_windows if w["account"] in accounts]}
        wait = saved.get("wait")
        # The first-stretch route gate already serves both deciders and lifts
        # stability only for a change that actually relieves this account.
        closures = {aid: item["reason"] for aid, item in
                    saved.get("rule", {}).get("closed_routes", {}).items()}
        if wait and wait.get("reason") in {"turn", "hard_cap"} and wait.get("account"):
            closures[wait["account"]] = wait["reason"]
        closures.update(victims.get(p["key"], {}))
        if fleet.enabled and any(a in fleet.accounts and r == "turn" for a, r in closures.items()):
            closures.update({a: "turn" for a in fleet.accounts})
        closures.update({aid: "hard_cap" for aid in accounts & hard})
        closed = {}
        for aid, reason in sorted(closures.items()):
            ahead = max(pools.get(aid, {}).get("ahead", []), default=0)
            if aid not in accounts or not (
                    reason == "turn" and ahead > 0 or reason == "hard_cap" and aid in hard):
                continue
            until = (now + ahead * 3600 if reason == "turn" else
                     min(pools[aid]["until"], default=None))
            text = (f"{aid} ran {ahead:.2f} h ahead of its line; this program waits by rank there"
                    if reason == "turn" else f"{aid} would pass its hard cap on committed work")
            own = [w for w in windows if w["account"] == aid and not window_stale(w, now)]
            bindings = [w["id"] for w in own if
                        (window_ahead(w, now, cfg["aim"]) == ahead if reason == "turn" else
                         number(w.get("used")) and number(w.get("limit")) and
                         w["used"] + w.get("in_flight_p90", 0) + w.get("committed_p90", 0) +
                          reserve(w, now) > cfg["hard_cap"] * w["limit"])]
            if fleet.enabled and aid in fleet.accounts and reason == "turn":
                bindings = [w["id"] for w in fleet.funding]
                text = f"ChatGPT's fleet ran {ahead:.2f} h ahead of its combined line; this program waits by rank there"
            closed[aid] = {"reason": reason, "until": until, "binding_windows": bindings,
                           "why": text + "; closed to new work for the first stretch"}
        if closed:
            rule["closed_routes"] = closed
        rule["hard"] = sorted(set(rule["hard"]) | closed.keys())
        if p["state"] == "halted":
            rule.update(pause="halt", until=None, why="Dan halted this program; only Dan resumes it")
        cap = p.get("cap")
        if isinstance(cap, dict):
            spent = saved.get("cap_spend", {})
            for pool, ceiling in cap.items():
                relevant = [w for w in windows if w["pool"] == pool and dated(w)]
                amounts = {w["id"]: _cap_amount(ceiling, w["limit"]) for w in relevant}
                reached = any(amounts[w["id"]] is not None and spent.get(w["id"], 0) >= amounts[w["id"]]
                              for w in relevant)
                if reached:
                    rule.update(pause="cap", until=None, why=f"Dan's {pool} cap is reached; needs you")
                    rule["binding_windows"] = [w["id"] for w in relevant
                                               if amounts[w["id"]] is not None
                                               and spent.get(w["id"], 0) >= amounts[w["id"]]]
        if not rule.get("pause"):
            binding_accounts = active_accounts(p, windows)
            total_delta = {w["id"]: credit.get(w["id"], 0) - baseline.get(w["id"], 0)
                      for w in windows if dated(w) and not window_stale(w, now) and w["account"] in binding_accounts
                      and saved.get("credit_rates", {}).get(w["id"], 0) > 0}
            delta = {wid: line_credit.get(wid, credit.get(wid, 0)) -
                       line_baseline.get(wid, baseline.get(wid, 0)) for wid in total_delta}
            if fleet.enabled and set(fleet.accounts) & binding_accounts:
                total = fleet.credit_hours({"credit_hours": credit}) - fleet.credit_hours({"credit_hours": baseline})
                scaling = (fleet.credit_hours({"credit_hours": line_credit}) -
                           fleet.credit_hours({"credit_hours": line_baseline}))
                for w in fleet.funding:
                    total_delta.pop(w["id"], None)
                    delta.pop(w["id"], None)
                if any(saved.get("credit_rates", {}).get(w["id"], 0) > 0 for w in fleet.funding):
                    for w in fleet.funding:
                        total_delta[w["id"]], delta[w["id"]] = total, scaling
            rule["overhead_balances"] = [
                {"window": w["id"], "account": w["account"],
                 "balance_hours": total_delta[w["id"]], "bucket_hours": cfg["credit_hours"]}
                for w in windows if w["id"] in total_delta and
                saved.get("overhead_seats", {}).get(w["id"])]
            rule["overhead_overruns"] = [
                {"window": w["id"], "account": w["account"], "pool": w["pool"],
                 "seats": overrun_seats(p, w, windows, saved)}
                for w in windows if total_delta.get(w["id"], 0) < 0 and
                (total_delta[w["id"]] <= -cfg["throttle_hours"] or delta.get(w["id"], 0) >= 0) and
                delta.get(w["id"], 0) > -cfg["throttle_hours"] and
                saved.get("overhead_seats", {}).get(w["id"])]
            step = None
            if delta and min(delta.values()) <= -cfg["throttle_hours"]:
                rule.update(lines=max(1, lines - 1),
                            throttle_accounts=sorted({w["account"] for w in windows
                                                      if delta.get(w["id"], 0) <= -cfg["throttle_hours"]}))
                causes = [w for w in windows if delta.get(w["id"], 0) <= -cfg["throttle_hours"]]
                step = "fell"
            elif delta and min(delta.values()) >= cfg["throttle_hours"]:
                rule.update(lines=min(p["max_lines"], lines + 1))
                causes = [w for w in windows if w["id"] in delta]
                step = "gained"
            if step:
                rule["binding_windows"] = [w["id"] for w in causes]
                from oc_allocator_cockpit import _landing_text, _number
                facts = []
                fleet_credit_shown = False
                for w in causes:
                    fleet_credit = fleet.enabled and fleet.applies(w)
                    if fleet_credit and fleet_credit_shown:
                        continue
                    fleet_credit_shown |= fleet_credit
                    balance = (fleet.credit_hours({"credit_hours": credit}) if fleet_credit else
                               credit.get(w["id"], 0))
                    scaling = (fleet.credit_hours({"credit_hours": line_credit}) if fleet_credit else
                               line_credit.get(w["id"], balance))
                    position = ("on its share" if scaling == 0 else
                                f"{_number(abs(scaling))} h "
                                f"{'over its share' if scaling < 0 else 'in hand'}")
                    total = ""
                    if not math.isclose(balance, scaling, rel_tol=1e-9, abs_tol=1e-9):
                        total_position = ("on its share" if balance == 0 else
                                          f"{_number(abs(balance))} h "
                                          f"{'over its share' if balance < 0 else 'in hand'}")
                        total = f"; total credit is {total_position}"
                    projected = landing(w, now)
                    state_word = pool_state(w, now, cfg)
                    if fleet_credit:
                        facts.append(f"its ChatGPT fleet line-scaling credit is {position}{total}")
                    else:
                        facts.append(f"its {w['account']} line-scaling credit is {position}{total}"
                                     f" ({'lands ' if projected is not None else ''}"
                                     f"{_landing_text(w, now)}; {state_word})")
                proposed = min(rule["lines"], p["max_lines"])
                action = ("loses a line" if proposed == lines - 1 else
                          "gains a line" if proposed == lines + 1 else
                          f"keeps {proposed} {'line' if proposed == 1 else 'lines'}")
                rule["why"] = ("; ".join(facts) +
                               f"; its line-scaling credit {step} at least {cfg['throttle_hours']} h since the last lines change,"
                               f" so it {action}")
            if p.get("hold_lines") is not None:
                rule.update(lines=p["hold_lines"], why="Dan holds these lines")
                rule["binding_windows"] = []
            rule["lines"] = min(rule["lines"], p["max_lines"])
            rule["start_pools"] = sorted(a for a in accounts if a not in watch | hard and
                                         a not in closed and
                                         state["pools"].get(a, {}).get("unfilled_looks", 0) >= 2)
            if closed:
                rule["why"] = "; ".join([*(item["why"] for item in closed.values()),
                                         *([rule["why"]] if rule.get("why") else [])])
                rule["binding_windows"] = sorted(set(rule["binding_windows"]) |
                    {wid for item in closed.values() for wid in item["binding_windows"]})
        saved["rule"] = rule
        p["rule"], p["credit_hours"] = copy.deepcopy(rule), copy.deepcopy(credit)
        p["current"]["lines"] = lines
    if hard_accounts is not None:
        hard_accounts.update(hard)
    if watch_accounts is not None:
        watch_accounts.update(watch)
    return problem


def price_cell(p, seat, ladder):
    return (p.get("prices") or {}).get((seat["seat"], ladder), {})


def login_expiry(windows, account):
    return min((w["resets_at"] for w in windows if w["account"] == account and dated(w)
                and number(w.get("used")) and number(w.get("limit")) and w["used"] < w["limit"]),
               default=math.inf)


def routes_for(p, ladder, windows, block=None):
    rows = []
    for order, seat in enumerate((block or p["ladders"][ladder]).get("seats", [])):
        for route in seat.get("routes") or [{"agent": seat["agent"], "pool": None}]:
            cells = price_cell(p, seat, ladder)
            matching = [w for w in windows if
                        (route["pool"] in {w["pool"], w["account"]} if route.get("pool") else w["id"] in cells)]
            accounts = sorted({w["account"] for w in matching}) or [route.get("pool")]
            for account in accounts:
                expiry = login_expiry(matching, account)
                pool = next((w["pool"] for w in matching if w["account"] == account), route.get("pool"))
                rows.append({**seat, "agent": route["agent"], "account": account,
                             "pool": pool, "_order": order, "_expiry": expiry})
    return sorted(rows, key=lambda s: (-s["q"], s["_expiry"],
                                      -p.get("speed", {}).get(s["seat"], 1), s["_order"], s["agent"],
                                      str(s["account"])))


def rolling_peak(window, mean_spend, start, end):
    """Exact constant first-period profile, at its and history's breakpoints.

    Calls are native window debits. Without call clocks the aggregate is aged
    evenly over its width, an estimate. First-use windows do not age out.
    """
    width = window.get("seconds")
    if not width or width <= 0 or window.get("opens_at_first_use"):
        return (window.get("used") or 0) + mean_spend
    calls = window.get("calls")
    reading = window.get("observed_at", start)
    if calls is not None:
        # A newer meter replaces covered calls; later calls remain incremental.
        newer = [c for c in calls if c["at"] > reading]
        covered = [c for c in calls if start - width < c["at"] <= reading]
        total = sum(c["amount"] for c in covered)
        if abs(total - (window.get("used") or 0)) < 1e-8:
            history = covered + newer
            points = {start, end, start + width, end + width}
            points.update(c["at"] + width for c in history)
            points.update(c["at"] for c in history)
            rate = mean_spend / (end - start) if end > start else 0
            return max(sum(c["amount"] for c in history if t - width < c["at"] <= t) +
                       rate * max(0, min(t, end) - max(start, t - width))
                       for t in sorted(points) if start <= t <= end)
    points = sorted({start, end, min(end, start + width)})
    rate = mean_spend / (end - start) if end > start else 0
    return max((window.get("used") or 0) * max(0, 1 - (t - start) / width) +
               rate * min(width, max(0, t - start)) for t in points)


def combined_p90(parts, rho):
    mean = sum(p[0] for p in parts)
    sigmas = [max(0, p90 - mu) / 1.28 for mu, p90 in parts]
    return mean + 1.28 * math.sqrt((1 - rho) * sum(s * s for s in sigmas) +
                                  rho * sum(sigmas) ** 2)


# @beacon[
#   id=oc-allocator-loop@standing_allocation,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Completes standing seats through the existing saved-plan projection and observed line count; missing identities stay explicit rather than becoming invented seats or measured zero spend.,
# ]
def standing_allocation(p, current):
    """Complete recorded standing work, not a new choice of admitted alternatives."""
    from oc_allocator_cockpit import _plan
    row = _plan({**current, "key": p["key"]}, p)
    row["seats"] = fit_line_counts(row.get("seats") or {}, row.get("lines", 0))
    unknown = []
    for field in ("seats", "role_seats"):
        for name, chosen in list((row.get(field) or {}).items()):
            choices = chosen if isinstance(chosen, list) else [chosen]
            known = [s for s in choices if s.get("seat") and
                     s["seat"].partition("@")[0] not in ("None", "unknown")]
            if len(known) < len(choices):
                unknown.append(name)
            if not known:
                row[field].pop(name)
            else:
                row[field][name] = known if isinstance(chosen, list) else known[0]
    option = next((o for o in p.get("options", []) if o["audit_level"] == row.get("audit_level")), {})
    for name, block in p.get("ladders", {}).items():
        factor = ((row.get("lines") or 0) if name == "implementers" else
                  (option.get("eta", {}).get(name, 0) or 0) * (row.get("lines") or 0) +
                  (p.get("overhead_seat_hours_per_hour", {}).get(name, 0) or 0))
        if block.get("roles") and factor > 0 and not row["seats"].get(name):
            unknown.append(name)
    return row, sorted(set(unknown))


# @beacon[
#   id=oc-allocator-loop@ChatGPTFleet,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Owns ChatGPT reset-local funding components and the combined pace bucket and credit; physical accounts retain their own limits and standing future calls follow the selected fleet login.,
# ]
class ChatGPTFleet:
    """One ChatGPT funding owner, not a provider-wide fleet setting.

    A funding component has a physical source allowance and a fixed expiry.
    Funding spent through another login never replenishes that allowance.
    A single account deliberately keeps the original native kernel and rows.
    """

    def __init__(self, problem):
        self.problem, self.now = problem, problem["now"]
        from oc_allocator_compile import LANGUAGE
        self.cfg = problem.get("language", {}).get("defaults") or LANGUAGE["defaults"]
        self.windows = [w for w in problem.get("windows", []) if w.get("pool") == "chatgpt"]
        self.accounts = sorted({w["account"] for w in self.windows})
        self.enabled = len(self.accounts) > 1
        self._standing = {}
        self.funding = [w for w in self.windows if dated(w) and not scoped_window(w) and
                        not window_stale(w, self.now) and number(w.get("used")) and
                        number(w.get("limit"))]

    def applies(self, window):
        return self.enabled and window in self.funding

    def components(self, end, program=None):
        """Return each dated allowance separately, including future renewals."""
        result = []
        for w in self.funding:
            start, reset, initial = self.now, w["resets_at"], True
            while start < end and reset > start:
                available = max(0, self.cfg["aim"] * w["limit"] -
                                (w["used"] if initial else 0) -
                                w.get("reserve_per_day", 0) * (reset - start) / 86400)
                pace = available / ((reset - start) / 3600)
                credit = (program or {}).get("credit_hours", {}).get(w["id"], 0) if initial else 0
                credit = min(self.cfg["credit_hours"], max(-self.cfg["credit_hours"], credit))
                result.append({
                    "id": f"{w['id']}|{start}|{reset}", "window": w["id"], "account": w["account"],
                    "unit": w["unit"], "kind": w["kind"], "start": start, "reset": reset,
                    "initial": initial, "pace": pace, "room": available,
                    "share": (program or {}).get("share", 1), "credit": credit * pace *
                    (program or {}).get("share", 1) +
                    ((program or {}).get("extras", {}).get(w["id"], 0) if initial else 0)})
                width = w.get("seconds")
                if not number(width) or width <= 0:
                    break
                start, reset, initial = reset, reset + width, False
        return result

    def room_at(self, component, at):
        """Honor captured pace in the initial allowance, never across a reset."""
        if at <= component["start"]:
            return 0
        at = min(at, component["reset"])
        if component["initial"]:
            w = next(w for w in self.funding if w["id"] == component["window"])
            previous_at, previous_room = self.now, 0
            for period, amount in zip(self.problem.get("periods", []), w.get("paced_room", [])):
                if period["end"] >= at:
                    if number(amount) and number(previous_room):
                        return previous_room + (amount - previous_room) * (
                            at - previous_at) / (period["end"] - previous_at)
                    break
                previous_at, previous_room = period["end"], amount
        return component["pace"] * (at - component["start"]) / 3600

    def allowance(self, component, at, *, extra=False):
        room = self.room_at(component, at)
        return room if extra else component["share"] * room + component["credit"]

    def credit_hours(self, program, field="credit_hours"):
        """Rate-weighted hours, with every component's own reset provenance."""
        components = self.components(self.now + 1)
        rate = sum(c["pace"] for c in components)
        return (sum(program.get(field, {}).get(c["window"], 0) * c["pace"] for c in components) /
                rate if rate else 0)

    def ahead(self):
        readings = [(window_ahead(w, self.now, self.cfg["aim"]),
                     self.cfg["aim"] * w["limit"] / (w["seconds"] / 3600))
                    for w in self.funding if w.get("seconds")]
        readings = [(hours, rate) for hours, rate in readings if hours is not None]
        rate = sum(rate for _, rate in readings)
        return sum(hours * rate for hours, rate in readings) / rate if rate else None

    def unfilled(self, threshold):
        projected = [((w.get("pace") or {}).get("projected_percent_at_reset") or {}).get("h6")
                     for w in self.funding]
        total = sum(w["limit"] for w in self.funding)
        return bool(total and all(number(value) for value in projected) and
                    sum(value * w["limit"] for value, w in zip(projected, self.funding)) <
                    threshold * 100 * total)

    def check(self, profiles, program=None, *, extra=False):
        """Allocate mean funding earliest expiry first, with no reset refund.

        This is the fill and evaluator's funding check. The solver uses these
        same components, allowances and checkpoints as explicit funding rows.
        Physical 95% room, hard caps and rolling windows are checked natively.
        """
        records = [(w, r) for w in self.funding for r in profiles.get(w["id"], [])
                   if number(r.get("mean"))]
        if not records:
            return {"fits": True, "funded": {}}
        end = max(r["end"] for _, r in records)
        components = self.components(end, program)
        cuts = sorted({self.now, end, *(r[k] for _, r in records for k in ("start", "end")),
                       *(c[k] for c in components for k in ("start", "reset") if self.now < c[k] < end)})
        spent = {c["id"]: 0 for c in components}
        for start, at in zip(cuts, cuts[1:]):
            for kind, unit in sorted({(w["kind"], w["unit"]) for w, _ in records}):
                demand = sum(r["mean"] * max(0, min(at, r["end"]) - max(start, r["start"])) /
                             max(1, r["end"] - r["start"]) for w, r in records
                             if (w["kind"], w["unit"]) == (kind, unit))
                active = [c for c in components if (c["kind"], c["unit"]) == (kind, unit) and
                          c["start"] < at <= c["reset"]]
                available = max(0, sum(self.allowance(c, at, extra=extra) - spent[c["id"]] for c in active))
                if demand > available + 1e-9:
                    return {"fits": False, "short_by": demand - available,
                            "until": min((c["reset"] for c in active), default=None),
                            "window": next((c["window"] for c in active), None), "funded": spent}
                for c in sorted(active, key=lambda c: (c["reset"], c["account"], c["id"])):
                    take = min(demand, max(0, self.allowance(c, at, extra=extra) - spent[c["id"]]))
                    spent[c["id"]] += take
                    demand -= take
        return {"fits": True, "funded": spent}

    def project(self, program, row, account):
        """Move only later ChatGPT calls; in-flight calls retain their account."""
        result = copy.deepcopy(row)
        if not account:
            return result
        result.setdefault("logins", {})["chatgpt"] = account.split(":", 1)[-1]
        for ladder, chosen, block, _roles in allocation_groups(program, result):
            for assigned in chosen if isinstance(chosen, list) else [chosen]:
                if any(route["pool"] == "chatgpt" for route in routes_for(
                        program, ladder, self.problem["windows"], block) if route["seat"] == assigned.get("seat")):
                    assigned["account"] = account
        return result

    def standing_for(self, window, program, end):
        """Kernel commitments exclude its own replacement and move later calls only."""
        key = window["id"], program.get("key", program.get("program")), end
        if key in self._standing:
            return self._standing[key]
        programs = self.problem.get("programs") or []
        complete = isinstance(programs, list) and programs and all(
            {"key", "state", "current", "ladders", "prices"} <= p.keys() for p in programs)
        if complete:
            source = {**self.problem, "language": {"defaults": self.cfg},
                      "periods": [{"start": self.now, "end": end}],
                      "seat_caps": self.problem.get("seat_caps", {})}
            room = FillRoom(source, chatgpt_account=window["account"])
            groups = [{"mean": sum(mu for mu, _ in parts), "p90": combined_p90(parts, .5)}
                      for (owner, wid), parts in room.own.items()
                      if owner != key[1] and wid == window["id"]]
            result = room.external_committed.get(window["id"], 0), groups
        else:
            matches = [w for w in self.windows if (w["kind"], w.get("scope", "account"), w["unit"],
                       w.get("model")) == (window["kind"], window.get("scope", "account"),
                                           window["unit"], window.get("model"))]
            result = (sum(w.get("committed_p90", 0) for w in matches),
                      [part for w in matches for part in w.get("other_commitments", [])])
        self._standing[key] = result
        return result


# @beacon[
#   id=oc-allocator-loop@FillRoom,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Books standing ChatGPT calls on the selected fleet route with shared reset-local funding; trial clones isolate bookings and fleet caches while read-only problem data and every native protection stay unchanged.,
# ]
class FillRoom:
    """Keep native bookings and private trials, with later GPT calls on one fleet route."""

    def __init__(self, problem, *, chatgpt_account=None):
        self.problem = problem
        self.used, self.own, self.counts, self.logins = {}, {}, {}, {}
        self.slots, self.account_choices = {}, {}
        self.cap_taken = {}
        self.standing_unknowns = {}
        self.fleet = ChatGPTFleet(problem)
        self.fleet_account = chatgpt_account or problem.get("chatgpt_fleet", {}).get("account")
        self.standing_rows = {}
        for p in problem["programs"]:
            if p["state"] == "running":
                reserve_current(self, p, p["current"], complete=True)
        # Standing future GPT calls follow the fleet. In-flight calls do not.
        self.account_choices.clear()
        self.logins.clear()
        self.external_committed = {}
        for w in problem["windows"]:
            groups = [parts for (_program, wid), parts in self.own.items() if wid == w["id"]]
            known = combined_p90([(sum(mu for mu, _ in parts), combined_p90(parts, .5))
                                  for parts in groups], .25)
            if self.fleet.enabled and w["pool"] == "chatgpt":
                hours = (problem["periods"][0]["end"] - problem["now"]) / 3600
                original = [cost_profile(p, standing_allocation(p, p["current"])[0], [w], hours).get(
                    w["id"], []) for p in problem["programs"] if p["state"] == "running"]
                known = combined_p90([(sum(mu for mu, _ in parts), combined_p90(parts, .5))
                                     for parts in original if parts], .25)
            self.external_committed[w["id"]] = max(0, w.get("committed_p90", 0) - known)
        self.original_external = copy.deepcopy(self.external_committed)
        if self.fleet.enabled and self.fleet_account:
            self.select_fleet(self.fleet_account)

    def select_fleet(self, account):
        """Reprice the remaining standing rows once the fresh fleet route is known."""
        if not self.fleet.enabled:
            return
        self.fleet_account = account
        ids = {w["id"] for w in self.fleet.windows}
        self.own = {pair: parts for pair, parts in self.own.items() if pair[1] not in ids}
        hours = (self.problem["periods"][0]["end"] - self.problem["now"]) / 3600
        for key, row in self.standing_rows.items():
            p = next(p for p in self.problem["programs"] if p["key"] == key)
            projected = self.fleet.project(p, row, account)
            for wid, parts in cost_profile(p, projected, self.fleet.windows, hours).items():
                self.own[key, wid] = parts
        for wid in ids:
            self.used[wid] = sum(mu for (_key, window), parts in self.own.items() if window == wid
                                 for mu, _ in parts)
            self.external_committed[wid] = 0
        for w in self.fleet.windows:
            if w["account"] == account:
                self.external_committed[w["id"]] = sum(self.original_external.get(source["id"], 0)
                    for source in self.fleet.windows if (source["kind"], source["scope"], source["unit"]) ==
                    (w["kind"], w["scope"], w["unit"]))

    def release(self, p):
        """Remove only this program before replacing its period-zero entry."""
        key = p["key"]
        self.standing_rows.pop(key, None)
        self.standing_unknowns.pop(key, None)
        self.own = {pair: parts for pair, parts in self.own.items() if pair[0] != key}
        self.slots = {pair: count for pair, count in self.slots.items() if pair[0] != key}
        self.cap_taken = {pair: count for pair, count in self.cap_taken.items() if pair[0] != key}
        self.account_choices = {pair: account for pair, account in self.account_choices.items() if pair[0] != key}
        self.used = {wid: sum(mu for (_program, window), parts in self.own.items()
                              if window == wid for mu, _ in parts)
                     for wid in {pair[1] for pair in self.own}}
        self.counts = {pool: sum(count for (_program, candidate), count in self.slots.items()
                                if candidate == pool) for pool in {pair[1] for pair in self.slots}}
        self.cap_counts()
        self.logins = {pool: account for (_program, pool), account in sorted(self.account_choices.items())}

    _TRIAL_SHARED = ("problem",)
    _TRIAL_COPIED = (
        "used", "own", "counts", "logins", "slots", "account_choices", "cap_taken",
        "standing_unknowns", "fleet", "fleet_account", "standing_rows",
        "external_committed", "original_external")

    def clone_for_trial(self):
        """Copy bookings and fleet caches without walking read-only problem data.

        One memo preserves aliases and dictionary order across copied members.
        Problem data, fleet defaults and window dictionaries are read-only during
        a trial; the fleet object, its lists and cached standing values are private.
        """
        trial = object.__new__(type(self))
        memo = {id(self): trial, id(self.problem): self.problem,
                id(self.fleet.cfg): self.fleet.cfg}
        memo.update((id(window), window) for window in self.fleet.windows)
        for name in self._TRIAL_SHARED:
            setattr(trial, name, getattr(self, name))
        for name in self._TRIAL_COPIED:
            setattr(trial, name, copy.deepcopy(getattr(self, name), memo))
        return trial

    def adopt(self, trial):
        for name in ("used", "own", "counts", "logins", "slots", "account_choices", "standing_unknowns",
                     "cap_taken", "standing_rows", "fleet_account", "external_committed"):
            setattr(self, name, getattr(trial, name))

    def cap_counts(self):
        """A departing block cannot lend its standing slot to another block."""
        base = {(p["key"], name, pool): count for p in self.problem["programs"]
                for name, pools in p.get("seat_cap_standing", {}).items() for pool, count in pools.items()}
        for pool in self.problem.get("seat_caps", {}):
            self.counts[pool] = sum(max(base.get(key, 0), self.cap_taken.get(key, 0))
                                    for key in base.keys() | self.cap_taken.keys() if key[2] == pool)

    def take(self, p, ladder, seat, hours, *, slots=1, extra=False, cap_key=None):
        now = self.problem["now"]
        available = importlib.import_module("allocator_windows").model_available
        unavailable = next((w for w in self.problem["windows"] if
                            w["account"] == seat.get("account") and
                            not available(w, seat["seat"], now=now)), None)
        if unavailable:
            return False, unavailable
        # A dormant support choice still binds quality and permission, not room.
        if hours <= 0:
            return True, None
        cfg = self.problem["language"]["defaults"]
        end = self.problem["periods"][0]["end"]
        caps = self.problem["seat_caps"]
        pool = seat.get("pool")
        if pool == "chatgpt" and self.logins.get(pool) not in (None, seat.get("account")):
            return False, next((w for w in self.problem["windows"] if
                                w["account"] == seat.get("account") and dated(w)), None)
        if pool == "chatgpt" and self.fleet.enabled and not self.logins.get(pool):
            self.select_fleet(seat["account"])
        blocked = p.get("rule", {}).get("watch", []) + p.get("rule", {}).get("hard", [])
        if seat.get("account") in blocked:
            closure = p.get("rule", {}).get("closed_routes", {}).get(seat["account"])
            if closure:
                return False, next((w for w in self.problem["windows"] if
                                    w["id"] in closure["binding_windows"]), None)
            return False, next((w for w in self.problem["windows"] if w["account"] == seat["account"] and
                                number(w.get("used")) and number(w.get("limit")) and
                                w["used"] >= cfg["window_watch"] * w["limit"]), None)
        cap_pair = (p["key"], cap_key or ladder, pool)
        if pool in caps:
            base = p.get("seat_cap_standing", {}).get(cap_key or ladder, {}).get(pool, 0)
            taken = self.cap_taken.get(cap_pair, 0)
            increase = max(base, taken + slots) - max(base, taken)
            if increase and self.counts.get(pool, 0) + increase > caps[pool]:
                return False, None
        pending = []
        for w in self.problem["windows"]:
            if window_stale(w, now):
                continue
            cell = price_cell(p, seat, ladder).get(w["id"])
            if (not window_scope_matches(w, seat["seat"]) or
                    seat.get("account") not in (None, w["account"])):
                continue
            if w["id"] in p.get("rule", {}).get("watch_windows", []) + p.get("rule", {}).get("hard_windows", []):
                return False, w
            if cell is None:
                continue
            if not number(cell.get("mean")):
                continue                 # An unmeasured price never pauses a program.
            mean = cell["mean"] * hours
            high = (cell["p90"] if number(cell.get("p90")) else cell["mean"]) * hours
            wid, key = w["id"], (p["key"], w["id"])
            own = [*self.own.get(key, []), (mean, high)]
            all_programs = {k[0] for k in self.own if k[1] == wid} | {p["key"]}
            totals = [combined_p90(own if program == p["key"] else self.own[(program, wid)], 0.5)
                      for program in sorted(all_programs)]
            total_mean = sum(x[0] for k, parts in self.own.items() if k[1] == wid
                             for x in parts) + mean
            program_means = [sum(x[0] for x in own) if program == p["key"] else
                             sum(x[0] for x in self.own[(program, wid)]) for program in sorted(all_programs)]
            total_high = combined_p90(list(zip(program_means, totals)), 0.25)
            if number(w.get("used")) and number(w.get("limit")):
                if w["used"] + w.get("in_flight_p90", 0) + self.external_committed.get(
                        wid, 0) + total_high + reserve(w, now) > cfg["hard_cap"] * w["limit"]:
                    return False, w
                if self.fleet.applies(w) and (w["used"] + w.get("in_flight_p90", 0) +
                        self.external_committed.get(wid, 0) + total_high + reserve(w, now) > cfg["aim"] * w["limit"]):
                    return False, w
                if not dated(w) and w["used"] >= cfg["window_watch"] * w["limit"]:
                    return False, w
                if not dated(w):
                    if rolling_peak(w, total_mean, now, end) > w["limit"]:
                        return False, w
            paced = w.get("paced_room", [None])[0]
            if self.fleet.applies(w):
                total_profiles, own_profiles = {}, {}
                for candidate in self.fleet.funding:
                    candidate_id = candidate["id"]
                    total = total_mean if candidate_id == wid else self.used.get(candidate_id, 0)
                    own_total = (sum(x[0] for x in own) if candidate_id == wid else
                                 sum(x[0] for x in self.own.get((p["key"], candidate_id), [])))
                    total_profiles[candidate_id] = [{"start": now, "end": end, "mean": total}]
                    own_profiles[candidate_id] = [{"start": now, "end": end, "mean": own_total}]
                above_share = extra is True or (isinstance(extra, set) and bool(set(self.fleet.accounts) & extra))
                if not self.fleet.check(total_profiles)["fits"] or (
                        not above_share and not self.fleet.check(own_profiles, p)["fits"]):
                    return False, w
            elif dated(w) and number(paced):
                own_mean = sum(x[0] for x in own)
                rate = max(0, line_rate(w, now, cfg["aim"]) or 0) * p["share"]
                available = p["share"] * paced + p.get("credit_hours", {}).get(wid, 0) * rate
                above_share = extra is True or (isinstance(extra, set) and w["account"] in extra)
                if total_mean > paced or (not scoped_window(w) and not above_share and (own_mean > max(0, available) or
                                                              p.get("credit_hours", {}).get(wid, 0) < 0)):
                    return False, w
            pending.append((wid, key, own, total_mean))
        for wid, key, own, total in pending:
            self.own[key], self.used[wid] = own, total
        self.counts[pool] = self.counts.get(pool, 0) + slots
        if pool in caps:
            self.cap_taken[cap_pair] = self.cap_taken.get(cap_pair, 0) + slots
            self.cap_counts()
        key = (p["key"], pool)
        self.slots[key] = self.slots.get(key, 0) + slots
        if pool == "chatgpt":
            self.logins[pool] = seat.get("account")
            self.account_choices[key] = seat.get("account")
        return True, None


def release_at(w, now):
    if w is None:
        return None
    if number(w.get("resets_at")) and w["resets_at"] > now:
        return w["resets_at"]
    if w.get("seconds") and not w.get("opens_at_first_use"):
        return now + w["seconds"]
    return None


def seat_family(seat):
    return importlib.import_module("oc_allocator").model_family(seat.split("@", 1)[0])


def clean_seat(seat, *, lines=None):
    row = {k: seat[k] for k in ("agent", "seat")}
    if lines is not None:
        row["lines"] = lines
    return row


def allocation_groups(p, row):
    """Share role-local coverage between native pricing and standing occupancy."""
    groups = [(name, chosen, p["ladders"].get(name, {}),
                [r for r in p["ladders"].get(name, {}).get("roles", []) if r not in row.get("role_seats", {})])
              for name, chosen in row.get("seats", {}).items()]
    groups += [(p["role_overrides"][role]["ladder"], chosen, p["role_overrides"][role], [role])
               for role, chosen in (row.get("role_seats") or {}).items() if role in p.get("role_overrides", {})]
    return groups


def work_factor(p, row, ladder, seat, roles):
    """Seat-hours per hour for this choice, including its covered role fraction."""
    option = next((o for o in p.get("options", []) if o["audit_level"] == row.get("audit_level")), {"eta": {}})
    factor = (seat.get("lines", 1) if ladder == "implementers" else
              option.get("eta", {}).get(ladder, 0) * row.get("lines", 0) +
              p.get("overhead_seat_hours_per_hour", {}).get(ladder, 0))
    return factor * len(roles) / max(1, len(p["ladders"].get(ladder, {}).get("roles", [])))


def capped_bookings(problem, p, row):
    """Read working capped blocks and exact seat tickets from recorded choices."""
    bookings, tickets = {}, []
    for ladder, chosen, block, roles in allocation_groups(p, row):
        name = ("role:" + roles[0] if len(roles) == 1 and
                roles[0] in (row.get("role_seats") or {}) else ladder)
        for seat in chosen if isinstance(chosen, list) else [chosen]:
            if work_factor(p, row, ladder, seat, roles) <= 0:
                continue
            routes = [s for s in routes_for(p, ladder, problem["windows"], block)
                      if s["seat"] == seat.get("seat")]
            pool = next((s["pool"] for s in routes if s["agent"] == seat.get("agent")), None)
            if pool is None:
                cells = price_cell(p, seat, ladder)
                pool = next((w["pool"] for w in problem["windows"] if w["id"] in cells), None)
            pool = str(pool or "").split(":", 1)[0]
            if pool not in problem.get("seat_caps", {}):
                continue
            count = seat.get("lines", 1) if ladder == "implementers" else 1
            pools = bookings.setdefault(name, {})
            pools[pool] = pools.get(pool, 0) + count
            tickets.extend((pool, seat["seat"], tuple(str(r).replace("_", " ").replace("-", " ").casefold()
                                                      for r in roles)) for _ in range(count))
    return bookings, tickets


# @beacon[
#   id=oc-allocator-loop@book_seat_caps,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Matches every capped session against one recorded working seat; unmatched queue and outside sessions reduce new room while standing handoff bookings remain nontransferable.,
# ]
def book_seat_caps(problem, prices):
    """Freeze physical occupancy for this look; only a later observation frees it."""
    limits = problem.setdefault("seat_cap_limits", copy.deepcopy(problem.get("seat_caps", {})))
    tickets, roots = {}, {}
    for p in problem["programs"]:
        for root in (p["key"], p.get("program")):
            if root:
                roots[root] = p["key"]
        current, _ = standing_allocation(p, p["current"])
        booked, tickets[p["key"]] = capped_bookings(problem, p, current) if p["state"] == "running" else ({}, [])
        p["seat_cap_standing"] = booked
    occupied = {}
    sessions = (prices.get("running") or {}).get("sessions")
    if sessions is None:
        occupied.update(prices.get("occupied_seats") or {})
    else:
        seen = set()
        for session in sessions:
            sid = session.get("sid")
            if sid and sid in seen:
                continue
            if sid:
                seen.add(sid)
            pool = str(session.get("pool") or "").split(":", 1)[0]
            if pool not in limits:
                continue
            key = roots.get(session.get("program"))
            seat = observed_seat(session)
            role = str(session.get("seat_role") or session.get("role") or "").replace(
                "_", " ").replace("-", " ").casefold()
            match = next((t for t in tickets.get(key, []) if t[0] == pool and
                          seat and t[1] == seat["seat"] and role in t[2]), None)
            if match:
                tickets[key].remove(match)
            else:
                occupied[pool] = occupied.get(pool, 0) + 1
    problem["seat_cap_occupied"] = occupied
    problem["seat_caps"] = {pool: max(0, cap - occupied.get(pool, 0)) for pool, cap in limits.items()}
    problem["seat_cap_notes"] = []
    for pool, cap in limits.items():
        standing = sum(pools.get(pool, 0) for p in problem["programs"]
                       for pools in p["seat_cap_standing"].values())
        total = standing + occupied.get(pool, 0)
        if total > cap:
            problem["seat_cap_notes"].append(
                f"{pool.title()} is over its {cap}-seat cap: {total} standing or observed seats; "
                "standing work stays and new seats use the next permitted pool")


# @beacon[
#   id=oc-allocator-loop@enforce_seat_caps,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Rechecks actionable capped seats after every override and explains full-pool overflow; previews retain only physical standing bookings and departing handoff slots are never lent.,
# ]
def enforce_seat_caps(problem, allocation, *, preferred=None, fresh_logins=None):
    """One final cap authority for looks and undo; no new pause or refusal gate."""
    room = FillRoom(problem)
    preferred = {r["key"]: r for r in (preferred or {}).get("programs", [])}
    for row in allocation["programs"]:
        p = next((p for p in problem["programs"] if p["key"] == row["key"]), None)
        if p is None or p.get("preview_only"):
            continue
        room.release(p)
        def excess(candidate):
            booked, _ = capped_bookings(problem, p, candidate) if candidate.get("lines", 0) > 0 and (
                candidate.get("state") in {"running", "starting"}) else ({}, [])
            bad = set()
            for pool, cap in problem.get("seat_caps", {}).items():
                increase = sum(max(0, pools.get(pool, 0) -
                                   p.get("seat_cap_standing", {}).get(name, {}).get(pool, 0))
                               for name, pools in booked.items())
                if increase and room.counts.get(pool, 0) + increase > cap:
                    bad.add(pool)
            return bad
        bad = excess(row)
        if bad:
            original = preferred.get(row["key"])
            if original and not excess(original):
                row.update(copy.deepcopy(original))
                reserve_current(room, p, row)
            else:
                overflow = copy.deepcopy(p)
                overflow.update(pinned_until=None, pinned_allocation=None)
                replacement = fill_program(problem, overflow, room, extra=set(row.get("extras_accounts", [])),
                                           fresh_logins=fresh_logins)
                row.update(replacement)
            for pool in sorted(bad):
                limit = problem.get("seat_cap_limits", problem["seat_caps"])[pool]
                count = "four" if limit == 4 else str(limit)
                row["why"] += (f"; {pool.title()} is full: {count} seats already booked or observed; "
                               "its next permitted seat is used until a handoff frees room")
            row["changes"].append({"what": "the seat cap takes precedence over the stand or undo",
                                   "applies_at": "next handoff"})
            if fresh_logins is not None:
                fresh_logins[row["key"]] = {pool: label for pool, label in row.get("logins", {}).items()
                                            if pool in {"claude", "chatgpt"}}
        elif row.get("lines", 0) > 0 and row.get("state") in {"running", "starting"}:
            reserve_current(room, p, row)
    # A normal solver or fill overflow deserves the same explanation as an
    # overridden fifth seat; read the completed fleet booking, not queue order.
    for row in allocation["programs"]:
        p = next((p for p in problem["programs"] if p["key"] == row["key"]), None)
        if p is None or p.get("preview_only") or not row.get("lines"):
            continue
        for ladder, chosen, block, roles in allocation_groups(p, row):
            name = "role:" + roles[0] if len(roles) == 1 and roles[0] in row.get("role_seats", {}) else ladder
            chosen = chosen if isinstance(chosen, list) else [chosen]
            quality = min((s["q"] for s in block.get("seats", [])
                           if any(s["seat"] == c["seat"] for c in chosen)), default=1)
            for route in routes_for(p, ladder, problem["windows"], block):
                pool = route["pool"]
                if (pool not in problem.get("seat_caps", {}) or route["q"] <= quality or
                        p.get("seat_cap_standing", {}).get(name, {}).get(pool, 0) or
                        room.counts.get(pool, 0) < problem["seat_caps"][pool] or
                        f"{pool.title()} is full" in row["why"]):
                    continue
                limit = problem.get("seat_cap_limits", problem["seat_caps"])[pool]
                count = "four" if limit == 4 else str(limit)
                row["why"] += (f"; {pool.title()} is full: {count} seats already booked or observed; "
                               "it uses its next permitted seat")
    allocation.setdefault("notes", []).extend(
        n for n in problem.get("seat_cap_notes", []) if n not in allocation.get("notes", []))
    allocation["waiting"] = [{"key": r["key"], **r["wait"]} for r in allocation["programs"] if r.get("wait")]


def cost_profile(p, row, windows, hours=1, *, trusted=False):
    """Price working ladder and role choices in each window, never across units."""
    costs = {}
    for ladder, chosen, block, roles in allocation_groups(p, row):
        chosen = chosen if isinstance(chosen, list) else [chosen]
        for seat in chosen:
            factor = work_factor(p, row, ladder, seat, roles)
            if factor <= 0 or hours <= 0:
                continue
            for w in windows:
                if not choice_uses_window(p, row, ladder, seat, block, w, windows):
                    continue
                cell = (p.get("prices") or {}).get((seat["seat"], ladder), {}).get(w["id"])
                if (cell is not None and number(cell.get("mean")) and
                        not (trusted and cell.get("label") == "unmeasured")):
                    high = cell.get("p90") if number(cell.get("p90")) else cell["mean"]
                    costs.setdefault(w["id"], []).append((cell["mean"] * hours * factor,
                                                          high * hours * factor))
    return costs


def cost_accounts(p, room):
    """Read positive booked work, not zero cells or alternative priced routes."""
    return {w["account"] for w in room.problem["windows"]
            if any(mu > 0 or high > 0 for mu, high in room.own.get((p["key"], w["id"]), []))}


# @beacon[
#   id=oc-allocator-loop@extras_context,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Publishes account-only Extras as debt neutralization plus spend above the ordinary bucket; scoped pace has no separate share or grant and bookkeeping adds no pool capacity.,
# ]
def extras_context(problem, p, row, *, spend=None):
    """Project a granted row for price checks, keeping debt and physical spend separate."""
    now, cfg = problem["now"], problem["language"]["defaults"]
    if spend is None:
        hours = (problem["periods"][0]["end"] - now) / 3600
        spend = {wid: sum(mu for mu, _ in parts)
                 for wid, parts in cost_profile(p, row, problem["windows"], hours).items()}
    grants, evidence = {}, {}
    for w in problem["windows"]:
        wid = w["id"]
        if scoped_window(w) or w["account"] not in row.get("extras_accounts", []) or spend.get(wid, 0) <= 0:
            continue
        rate = line_rate(w, now, cfg["aim"])
        room = w.get("paced_room", [None])[0]
        if rate is None or not number(room):
            continue
        credit = min(cfg["credit_hours"], max(-cfg["credit_hours"], p.get("credit_hours", {}).get(wid, 0)))
        allowance = p["share"] * (room + credit * max(0, rate))
        debt = max(0, -allowance)
        actual = max(0, spend[wid] - max(0, allowance))
        if debt + actual <= 0:
            continue
        grants[wid] = debt + actual
        evidence[wid] = {"account": w["account"], "ordinary_allowance": allowance,
                         "debt_neutralization": debt, "actual_extras_spend": actual,
                         "context_grant": grants[wid]}
    return {"extras": grants, "extras_context": evidence} if grants else {}


def choice_uses_window(p, row, ladder, seat, block, window, windows):
    """Match this choice's route and login, not another seat's active account."""
    if not window_scope_matches(window, seat.get("seat")):
        return False
    account = seat.get("account")
    login = row.get("logins", {}).get(window["pool"])
    if account is None and login:
        account = login if ":" in login else f"{window['pool']}:{login}"
    if account is not None and account != window["account"]:
        return False
    routes = [r for r in routes_for(p, ladder, windows, block) if r["seat"] == seat.get("seat")]
    return any(r["account"] == window["account"] for r in routes) if routes else (
        window["id"] in (p.get("prices") or {}).get((seat.get("seat"), ladder), {}))


def uses_scoped_window(p, window, windows, row=None):
    """Read working selected seats, including role overrides, in one scope."""
    row = p["current"] if row is None else row
    return any(choice_uses_window(p, row, ladder, seat, block, window, windows) and
               work_factor(p, row, ladder, seat, roles) > 0
               for ladder, chosen, block, roles in allocation_groups(p, row)
               for seat in (chosen if isinstance(chosen, list) else [chosen]))


def capped_assignments(p, allocation, windows):
    """Use the withdrawn-seat path for roles on a capped model or product."""
    return {(kind, name) for kind, choices in (
                ("ladder", allocation.get("seats") or {}),
                ("role", allocation.get("role_seats") or {}))
            for name, chosen in choices.items()
            for seat in (chosen if isinstance(chosen, list) else [chosen])
            for w in windows if w["id"] in p.get("rule", {}).get("hard_windows", []) and
            choice_uses_window(p, allocation,
                               p["role_overrides"][name]["ladder"] if kind == "role" else name,
                               seat, p["role_overrides"][name] if kind == "role" else p["ladders"].get(name, {}),
                               w, windows) and uses_scoped_window(p, w, windows, allocation)}


# @beacon[
#   id=oc-allocator-loop@forced_accounts,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Finds active native limits or explicit model unavailability; only a proposal relieving that scope lifts stability and stale availability never closes a route.,
# ]
def forced_accounts(p, windows=(), after=None, *, now=None):
    """Share one account-local exception for fills, pins, dwell and seat stand.

    Candidate routes still obey every admitted watch and hard cap. Stability
    exceptions concern current work only, and a proposal must relieve it.
    Native mean reductions include same-account cuts; route removal also
    handles unmeasured prices without inventing a forecast.
    """
    rule = p.get("rule", {})
    forced = active_accounts(p, windows) & set(rule.get("watch", []) + rule.get("hard", []))
    available = importlib.import_module("allocator_windows").model_available
    def unavailable(row):
        return {
            w["account"] for ladder, chosen, block, roles in allocation_groups(p, row)
            for seat in (chosen if isinstance(chosen, list) else [chosen])
            for w in windows if choice_uses_window(p, row, ladder, seat, block, w, windows) and
            work_factor(p, row, ladder, seat, roles) > 0 and not available(w, seat["seat"], now=now)}
    unavailable_before = unavailable(p["current"])
    forced |= unavailable_before
    scoped = [w for w in windows if
              w["id"] in rule.get("watch_windows", []) + rule.get("hard_windows", []) and
              uses_scoped_window(p, w, windows)]
    if after is None or after.get("state") == "paused":
        return forced | {w["account"] for w in scoped}
    before_chosen = active_accounts({**p, "running_accounts": []}, windows)
    after_chosen = active_accounts({**p, "current": after, "running_accounts": []}, windows)
    relieved = before_chosen - after_chosen
    before_cost = cost_profile(p, p["current"], windows)
    after_cost = cost_profile(p, after, windows)
    relieved.update(w["account"] for w in windows
                    if sum(mu for mu, _ in before_cost.get(w["id"], [])) >
                     sum(mu for mu, _ in after_cost.get(w["id"], [])))
    relieved |= unavailable_before - unavailable(after)
    return (forced & relieved) | {w["account"] for w in scoped if
                                 not uses_scoped_window(p, w, windows, after) or
                                 sum(mu for mu, _ in before_cost.get(w["id"], [])) >
                                 sum(mu for mu, _ in after_cost.get(w["id"], []))}


# @beacon[
#   id=oc-allocator-loop@reserve_current,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Replaces native costs and working slots with recorded-cast completion; standing ChatGPT calls follow the fleet route while capped departures and dormant choices keep their native meaning.,
# ]
def reserve_current(room, p, row, *, complete=False):
    """Replace work; complete only retained standing facts, never a new proposed cast."""
    row, unknown = standing_allocation(p, row) if complete else (row, [])
    room.release(p)
    if room.fleet.enabled:
        room.standing_rows[p["key"]] = copy.deepcopy(row)
        row = room.fleet.project(p, row, room.fleet_account)
    for name, pools in capped_bookings(room.problem, p, row)[0].items():
        for pool, count in pools.items():
            room.cap_taken[p["key"], name, pool] = count
    if unknown:
        room.standing_unknowns[p["key"]] = unknown
    hours = (room.problem["periods"][0]["end"] - room.problem["now"]) / 3600
    for wid, parts in cost_profile(p, row, room.problem["windows"], hours).items():
        room.own[(p["key"], wid)] = parts
        room.used[wid] = sum(x[0] for key, members in room.own.items() if key[1] == wid for x in members)
    for ladder, chosen, block, roles in allocation_groups(p, row):
        chosen = chosen if isinstance(chosen, list) else [chosen]
        for assigned in chosen:
            if hours * work_factor(p, row, ladder, assigned, roles) <= 0:
                continue
            route = next((s for s in routes_for(p, ladder, room.problem["windows"], block)
                          if s["seat"] == assigned.get("seat")), None)
            if route:
                slots = assigned.get("lines", 1) if ladder == "implementers" else 1
                room.counts[route["pool"]] = room.counts.get(route["pool"], 0) + slots
                key = (p["key"], route["pool"])
                room.slots[key] = room.slots.get(key, 0) + slots
                if route["pool"] == "chatgpt":
                    room.logins["chatgpt"] = "chatgpt:" + row.get("logins", {}).get("chatgpt", route["account"].split(":")[-1])
                    room.account_choices[key] = room.logins["chatgpt"]
    room.cap_counts()


def row_template(p):
    """Keep the unchanged minimum total-credit figure beside its source window."""
    credits = p.get("credit_hours", {})
    source = min(credits, key=lambda wid: (credits[wid], wid), default=None)
    return {"key": p["key"], "words": p["words"], "class": p["class"], "care": p["care"],
            "state": "running", "lines": p["rule"].get("lines", p["current"]["lines"]),
            "audit_level": p["current"].get("audit_level"), "final_audit": p.get("final_audit", False),
            "seats": {}, "role_seats": {}, "logins": {}, "wait": None,
            "binding_windows": list(p["rule"].get("binding_windows", [])),
            "pace_hours": min(credits.values(), default=0), "pace_window": source,
            "finish": {"median": None, "p90": None}, "why": "", "to_change_it": [],
            "break_even": "", "changes": [], "steer": None}


def fit_line_counts(seats, lines):
    seats = copy.deepcopy(seats)
    if not isinstance(seats.get("implementers"), list):
        return seats
    left, chosen = max(0, lines), []
    for row in seats["implementers"]:
        amount = min(left, row.get("lines", 1))
        if amount:
            chosen.append({**row, "lines": amount})
            left -= amount
    if left and chosen:
        chosen[-1]["lines"] += left
    seats["implementers"] = chosen
    return seats


def forbidden_assignments(p, allocation):
    """Find withdrawn choices, including role exceptions Dan has deleted."""
    removed = set()
    for kind, definitions, assignments in (
            ("ladder", p["ladders"], allocation.get("seats") or {}),
            ("role", p.get("role_overrides", {}), allocation.get("role_seats") or {})):
        for name, chosen in assignments.items():
            block = definitions.get(name, {})
            if kind == "role" and name not in definitions:
                removed.add((kind, name))
                continue
            if name not in definitions or block.get("strict"):
                continue
            allowed = {seat["seat"] for seat in block.get("seats", [])}
            chosen = chosen if isinstance(chosen, list) else [chosen]
            if any(seat["seat"] not in allowed for seat in chosen):
                removed.add((kind, name))
    return removed


def removal_only_choices(p, removed):
    """An explicit permission edit does not bypass stability for other choices."""
    p = copy.deepcopy(p)
    for kind, definitions, assignments in (
            ("ladder", p["ladders"], p["current"].get("seats") or {}),
            ("role", p.get("role_overrides", {}), p["current"].get("role_seats") or {})):
        for name, chosen in assignments.items():
            if (kind, name) in removed or name not in definitions:
                continue
            chosen = chosen if isinstance(chosen, list) else [chosen]
            keep = {s["seat"] for s in chosen}
            definitions[name]["seats"] = [s for s in definitions[name].get("seats", []) if s["seat"] in keep]
    if p["current"].get("audit_level"):
        p["audit_level_fixed"] = p["current"]["audit_level"]
    return p


def room_wait(window):
    """A noun clause the existing WAITING renderer can put after 'for'."""
    period = window.get("period") or window.get("kind", "allowance")
    period = {"rolling_5h": "five-hour", "five_hour": "five-hour"}.get(period, period.replace("_", " "))
    return f"{window['account']}'s {period} room to reset"


# @beacon[
#   id=oc-allocator-loop@withdrawn_seat_reason,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Names the current ladder or role seats that must move and their existing admission or scoped-cap reason without changing any choice.,
# ]
def withdrawn_seat_reason(p, removed, capped):
    """Name only the actual withdrawn choices, not every seat in their group."""
    facts = []
    for kind, name in sorted(removed):
        definitions = p.get("role_overrides", {}) if kind == "role" else p["ladders"]
        assignments = p["current"].get("role_seats" if kind == "role" else "seats", {})
        chosen = assignments.get(name, [])
        allowed = {s["seat"] for s in definitions.get(name, {}).get("seats", [])}
        care = definitions.get(name, {}).get("care", p["care"])
        for seat in chosen if isinstance(chosen, list) else [chosen]:
            if (kind, name) not in capped and seat["seat"] in allowed:
                continue
            label = seat.get("agent") or seat["seat"]
            facts.append(f"{label}'s model or product allowance reached its hard cap" if (kind, name) in capped else
                         f"{label} is not admitted on the {name} {'role' if kind == 'role' else 'ladder'} at {care}")
    return "; ".join(dict.fromkeys(facts))


def wait_words(wait):
    from oc_allocator_cockpit import _when
    return (f"waits until {_when(wait['until'])} for {wait['for']}" if number(wait.get("until")) else
            f"waits for {wait['for']}")


def patience_words(p, language):
    q = language["tiers"]["acceptable"]["q"]
    hours = f"{p['patience_hours'] * math.log2(1 / q):.1f}".rstrip("0").rstrip(".")
    return f"waits up to about {hours} h for a preferred seat before taking an acceptable one"


# @beacon[
#   id=oc-allocator-loop@allocation_wait,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Names failed-fit and closed-login waits for both deciders; closures retain their ranked reason and binding account without pausing a program that found another route.,
# ]
def allocation_wait(p, windows, now, first_failure=None, *, patience_wait=None):
    """Describe a decided wait, including the closed login that exhausted admitted routes."""
    rule = p.get("rule", {})
    if rule.get("pause"):
        reason = rule["pause"]
        return {"reason": reason, "until": rule.get("until"),
                "window": next(iter(rule.get("binding_windows", [])), None),
                "account": rule.get("account"),
                "for": ("Dan to lift its cap" if reason == "cap" else
                        "Dan to resume it" if reason == "halt" else
                        "room to appear on its pool" if reason == "hard_cap" and rule.get("until") is None else
                         f"{rule['account']} to return to its line" if rule.get("account") else rule["why"])}
    closed = rule.get("closed_routes", {})
    aid = (first_failure or {}).get("account")
    aid = aid if aid in closed else next(iter(closed), None) if not first_failure else None
    if aid:
        item = closed[aid]
        return {"reason": item["reason"], "until": item["until"], "account": aid,
                "window": next(iter(item["binding_windows"]), None),
                "for": (f"{aid} to return to its line" if item["reason"] == "turn" else
                        f"room to appear on {aid}")}
    wait = copy.deepcopy(patience_wait) if patience_wait else {
        "until": release_at(first_failure, now),
        "reason": ("window_watch" if first_failure and not dated(first_failure) else
                   "hard_cap" if first_failure and number(first_failure.get("used")) and
                   number(first_failure.get("limit")) and
                   first_failure["used"] >= first_failure["limit"] else "patience"),
        "window": (first_failure or {}).get("id"),
        "for": room_wait(first_failure) if first_failure else "room inside an admitted seat's bucket"}
    capped = capped_assignments(p, p["current"], windows)
    removed = forbidden_assignments(p, p["current"]) | capped
    if removed:
        empty_roles = [role for block in list(p["ladders"].values()) + list(p.get("role_overrides", {}).values())
                       if not block.get("strict") and not block.get("seats") for role in block.get("roles", [])]
        if empty_roles:
            wait = {"until": None, "reason": "seat_not_admitted",
                    "for": "Dan to admit a seat for " + ", ".join(empty_roles)}
        if not patience_wait and wait["reason"] == "patience":
            wait["reason"] = "hard_cap" if capped else "seat_not_admitted"
    return wait


# @beacon[
#   id=oc-allocator-loop@fill_program,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Tries admitted overflow and smaller positive line counts in private booking trials before a ranked wait; retained casts cannot restore a closed login or split the fresh ChatGPT fleet account.,
# ]
def fill_program(problem, p, room, *, extra=False, _permission_retry=False, fresh_logins=None):
    """Try permitted overflow in private booking trials; never restore a closed login."""
    room.release(p)
    row, now = row_template(p), problem["now"]
    rule = p.get("rule", {})
    fleet_account = room.logins.get("chatgpt")
    global_move = bool(fleet_account and any(a.startswith("chatgpt:") and a != fleet_account for a in
                       active_accounts({**p, "running_accounts": []}, problem["windows"])))
    current_forced = forced_accounts(p, problem["windows"], now=now)
    capped = capped_assignments(p, p["current"], problem["windows"])
    removed = forbidden_assignments(p, p["current"]) | capped
    if removed:
        p = removal_only_choices(p, removed)
        if p["current"]["lines"] > 0:
            row["lines"] = min(row["lines"], p["current"]["lines"])
    if rule.get("pause"):
        reason = rule["pause"]
        row.update(state="halted" if reason == "halt" else "paused", lines=0, why=rule["why"],
                   seats={}, role_seats={},
                   wait=allocation_wait(p, problem["windows"], now))
        return row
    if p.get("core_paused"):
        row.update(state="paused", lines=0, seats={}, role_seats={}, wait=None, core_paused=True,
                   why="Dan paused this program in Program Core; the allocator starts and steers nothing")
        return row
    if p.get("core_unknown"):
        row.update(state="waiting", lines=0, seats={}, role_seats={}, wait=None, core_unknown=True,
                   why="Program Core cannot read this program's state (unknown); the allocator starts it no work")
        return row
    if p["state"] == "planned_running":
        row.update(state="planned_running", lines=0, seats={}, role_seats={}, wait=None,
                   why="a launch was attempted for this program and no session is observed now; "
                       "it is never started twice and no steer is sent")
        return row
    if p.get("hold") and p["state"] != "running":
        row.update(state="held", lines=0, why="Dan holds its place in the queue; it is not started or resumed")
        return row
    pinned = (p.get("pinned_until") and p["pinned_until"] > now and
              p.get("pinned_allocation") and not removed)
    def keep_pin():
        row.update({k: copy.deepcopy(p["pinned_allocation"][k]) for k in
                    ("lines", "seats", "role_seats", "audit_level", "final_audit", "logins")
                    if k in p["pinned_allocation"]})
        row["why"] = "Dan's undo pins the previous allocation for six hours"
        row["binding_windows"] = []
        reserve_current(room, p, row, complete=True)
        if fresh_logins is not None:
            fresh_logins.pop(p["key"], None)
        return row
    if pinned and not current_forced:
        return keep_pin()
    if p["state"] == "queued" and not rule.get("start_pools"):
        row.update(state="waiting", lines=0, why="its queue turn waits for two unfilled looks on a pool it may use")
        return row
    levels = p.get("audit_levels") or [{"level": p["current"].get("audit_level"), "q": 1}]
    fixed = p.get("audit_level_fixed")
    if fixed:
        levels = [a for a in levels if a["level"] == fixed]
    elif p.get("audit_strict") or p["care"] == "strict":
        actual = [a for a in levels if a["level"] == p["current"].get("audit_level")]
        levels = actual or levels
    levels = sorted(levels, key=lambda a: -a["q"])
    first_failure, patience_wait = None, None
    for level in levels:
        trial = room.clone_for_trial()
        selected, logins, login_order, families = {}, {}, {}, set()
        hours = (problem["periods"][0]["end"] - now) / 3600
        if number(p.get("backlog_line_hours")):
            hours = min(hours, p["backlog_line_hours"] / max(1, row["lines"]))
        option = next((o for o in p["options"] if o["audit_level"] == level["level"]), {"eta": {}})
        overrides = p.get("role_overrides", {})
        blocks = [(name, {**block, "roles": [role for role in block.get("roles", [])
                                           if role not in overrides]}, None)
                  for name, block in p["ladders"].items()]
        blocks += [(block["ladder"], block, role) for role, block in overrides.items()]
        deciding = p.get("rules", problem.get("rules", {})).get("deciding_ladders", [])
        blocks.sort(key=lambda v: (v[0] != "implementers", v[0] in deciding, v[0], v[2] or ""))
        good = row["lines"] > 0
        role_selected = {}
        for ladder, block, override_role in blocks:
            if not block.get("roles"):
                continue
            count = row["lines"] if ladder == "implementers" else 1
            selections = []
            for _ in range(count):
                choices, blocked = [], []
                for seat in routes_for(p, ladder, problem["windows"], block):
                    if ladder in deciding and seat_family(seat["seat"]) in families:
                        continue
                    # A maker must leave an admitted different-family deciding seat.
                    if ladder == "implementers" and any(
                            not any(seat_family(s["seat"]) not in families | {seat_family(seat["seat"])}
                                    for s in deciding_block.get("seats", []))
                            for d, deciding_block, _role in blocks if d in deciding and deciding_block.get("roles")):
                        continue
                    factor = (1 if ladder == "implementers" else
                              option.get("eta", {}).get(ladder, 0))
                    overhead = p.get("overhead_seat_hours_per_hour", {}).get(ladder, 0)
                    role_share = len(block["roles"]) / max(1, len(p["ladders"][ladder].get("roles", [])))
                    need = hours * (factor * (row["lines"] if ladder != "implementers" else 1) + overhead) * role_share
                    candidate = trial.clone_for_trial()
                    fits, refused = candidate.take(p, ladder, seat, need, extra=extra,
                                                   cap_key=f"role:{override_role}" if override_role else ladder)
                    if fits and p["state"] == "queued" and ladder == "implementers" and (
                            seat.get("account") not in rule["start_pools"]):
                        fits = False
                        refused = next((w for w in problem["windows"] if
                                        w["account"] == seat.get("account") and dated(w)), None)
                    if fits:
                        choices.append((seat, candidate))
                    else:
                        blocked.append((seat, refused))
                if not choices:
                    good = False
                    first_failure = blocked[0][1] if blocked else first_failure
                    break
                chosen, candidate = choices[0]
                higher = [(s, w) for s, w in blocked if s["q"] > chosen["q"]]
                waits = [(release_at(w, now), s, w) for s, w in higher]
                waits = [(at, s, w) for at, s, w in waits if at is not None and
                         (at - now) / 3600 <= p["patience_hours"] * math.log2(s["q"] / chosen["q"])]
                if waits:
                    at, preferred, w = min(waits, key=lambda v: (v[0], v[1]["agent"]))
                    patience_wait = {"until": at, "reason": "patience",
                                     "window": w["id"],
                                     "for": room_wait(w) + f" for a {preferred['tier']} seat ({preferred['agent']})"}
                    good = False
                    break
                trial = candidate
                selections.append(clean_seat(chosen, lines=1) if ladder == "implementers" else clean_seat(chosen))
                if ladder == "implementers":
                    families.add(seat_family(chosen["seat"]))
                if chosen.get("account") and ":" in chosen["account"]:
                    pool, login = chosen["account"].split(":", 1)
                    if pool not in {"claude", "chatgpt"}:
                        logins[pool] = login
                    elif need > 0:
                        order = (chosen["_expiry"], login)
                        if pool not in login_order or order < login_order[pool]:
                            login_order[pool], logins[pool] = order, login
            if not good:
                break
            if override_role:
                role_selected[override_role] = selections
            elif ladder == "implementers":
                merged = {}
                for s in selections:
                    key = (s["agent"], s["seat"])
                    if key not in merged:
                        merged[key] = s
                    else:
                        merged[key]["lines"] += s["lines"]
                selected[ladder] = list(merged.values())
            elif selections:
                selected[ladder] = selections[0]
        if good:
            room.adopt(trial)
            if fresh_logins is not None:
                fresh_logins[p["key"]] = {pool: label for pool, label in logins.items()
                                          if pool in {"claude", "chatgpt"}}
            row.update(seats=selected, role_seats=role_selected, logins=logins, audit_level=level["level"],
                       state="starting" if p["state"] == "queued" else "running",
                       why=rule.get("why") or
                       (f"strict keeps the cast as written; {p['class']} sets its bucket and patience"
                        if p["care"] == "strict" else
                         f"{p['class']} sets its bucket and patience; {p['care']} admits these tiers; expiring room goes first"))
            if pinned and not forced_accounts(p, problem["windows"], row):
                return keep_pin()
            row["break_even"] = patience_words(p, problem["language"])
            row["to_change_it"] = ["care careful → preferred seats only"] if p["care"] != "strict" else []
            if removed:
                row["why"] = withdrawn_seat_reason(p, removed, capped) + "; changes at the next boundary; " + row["why"]
            if row["state"] == "starting":
                advances = []
                for wid, parts in cost_profile(p, row, problem["windows"], hours).items():
                    w = next(w for w in problem["windows"] if w["id"] == wid)
                    pace = (line_rate(w, now, problem["language"]["defaults"]["aim"]) or 0) * p["share"]
                    if pace > 0:
                        advances.append(sum(mu for mu, _ in parts) / pace)
                row["pace_hours"] = -max(advances, default=0)
                row["why"] += "; its first launch is an advance, debited by measured spend at the next look"
            return row
    binding = (patience_wait or {}).get("window") or (first_failure or {}).get("id")
    if binding and binding not in row["binding_windows"]:
        row["binding_windows"].append(binding)
    wait = allocation_wait(p, problem["windows"], now, first_failure,
                           patience_wait=patience_wait)
    if rule.get("closed_routes") and current_forced or global_move:
        if not _permission_retry:
            for lines in range(row["lines"] - 1, 0, -1):
                less = copy.deepcopy(p)
                less["rule"]["lines"] = lines
                trial = room.clone_for_trial()
                smaller = fill_program(problem, less, trial, extra=extra, _permission_retry=True,
                                       fresh_logins=fresh_logins)
                if smaller["state"] == "running" and smaller["lines"]:
                    room.adopt(trial)
                    return smaller
        cause = rule.get("why", "")
        if global_move and not rule.get("closed_routes"):
            wait.update(reason="fleet_account", account=fleet_account,
                        **{"for": f"room on {fleet_account} for the fleet's new ChatGPT work"})
            cause = f"the fleet's new ChatGPT work uses {fleet_account}"
        row.update(state="paused", lines=0, seats={}, role_seats={}, wait=wait,
                   why=(cause + "; no permitted seat has room for new work; waits by rank; " +
                        wait_words(wait)).lstrip("; "))
    elif removed:
        if not _permission_retry:
            for lines in range(row["lines"] - 1, 0, -1):
                less = copy.deepcopy(p)
                less["rule"]["lines"] = lines
                trial = room.clone_for_trial()
                smaller = fill_program(problem, less, trial, extra=extra, _permission_retry=True,
                                       fresh_logins=fresh_logins)
                if smaller["state"] == "running" and smaller["lines"]:
                    room.adopt(trial)
                    return smaller
        reason = withdrawn_seat_reason(p, removed, capped)
        row.update(state="waiting", lines=0, seats={}, role_seats={}, wait=wait,
                   why=f"{reason}; {wait_words(wait)}")
    elif p["state"] == "running":
        # Lack of forecast room, price or solver permission is not a fifth pauser.
        row.update(lines=(p["rule"]["lines"] if p.get("hold_lines") is not None else
                          min(p["rule"]["lines"], max(1, p["current"]["lines"]))),
                   seats=copy.deepcopy(p["current"]["seats"]),
                   role_seats=copy.deepcopy(p["current"].get("role_seats") or {}),
                   logins=copy.deepcopy(p["current"].get("logins") or {}),
                   audit_level=p["current"]["audit_level"],
                   why="its running allocation stands; a forecast or missing price never pauses it")
        if p["rule"].get("why"):
            row["why"] = p["rule"]["why"] + "; its cast stands"
        if current_forced and row["lines"] > max(1, p["current"]["lines"]):
            row["lines"] = min(row["lines"], max(1, p["current"]["lines"]))
            row["why"] += "; its chosen account is on window watch or at its hard cap; no increase there"
        row["seats"] = fit_line_counts(row["seats"], row["lines"])
        reserve_current(room, p, row, complete=True)
    else:
        row.update(state="waiting", lines=0, wait=wait,
                   why=f"{p['class']} patience and {p['care']} care: {wait_words(wait)}")
    row["break_even"] = patience_words(p, problem["language"])
    if pinned and row["state"] == "running" and not forced_accounts(p, problem["windows"], row):
        return keep_pin()
    return row


# @beacon[
#   id=oc-allocator-loop@extras_pools,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Uses private queued trials to find six-hour spare room unused by actionable starts; ChatGPT offers one combined fleet bucket while other providers keep account-local Extras and every scoped limit.,
# ]
def extras_pools(problem, room, rows):
    """Probe private bookings for six-hour spare room and actionable account-local work."""
    available = {}
    fleet = ChatGPTFleet(problem)
    for account in sorted({w["account"] for w in problem["windows"]}):
        windows = [w for w in problem["windows"] if w["account"] == account and dated(w) and
                   not window_stale(w, problem["now"])]
        fleet_account = fleet.enabled and account in fleet.accounts
        threshold = problem["language"]["defaults"]["unfilled"]
        unfilled_here = (fleet.unfilled(threshold) and all(unfilled(w, problem["now"], threshold)
                         for w in windows if scoped_window(w)) if fleet_account else
                         all(unfilled(w, problem["now"], threshold) for w in windows))
        if not windows or not unfilled_here:
            continue
        usable_queue = False
        for queued in problem["programs"]:
            if (queued["state"] != "queued" or not queued.get("can_act", True) or
                    queued.get("hold") or not queued.get("start") or
                    account not in program_accounts(queued, problem["windows"])):
                continue
            actual = next((r for r in rows if r["key"] == queued["key"] and r["state"] == "starting"), None)
            if actual is not None:
                if (bool(set(fleet.accounts) & cost_accounts(queued, room)) if fleet_account else
                        account in cost_accounts(queued, room)):
                    usable_queue = True
                    break
                continue
            probe = copy.deepcopy(queued)
            probe["rule"]["start_pools"] = fleet.accounts if fleet_account else [account]
            trial = room.clone_for_trial()
            preview = fill_program(problem, probe, trial)
            if (preview["state"] == "starting" and (bool(set(fleet.accounts) & cost_accounts(probe, trial))
                    if fleet_account else account in cost_accounts(probe, trial))):
                usable_queue = True
                break
        if not usable_queue:
            available[account] = windows
    return available


# @beacon[
#   id=oc-allocator-loop@greedy_fill,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Offers buckets and Extras with private booking trials and complete retained standing accounting and native grant evidence; next change names binding events and mixed-look previews make no real claims.,
# ]
def greedy_fill(problem, *, fresh_logins=None):
    """Fill unchanged claims with private trials and publish native grant and event evidence."""
    room = FillRoom(problem)
    fresh = {}
    rows, needs, started = [], [], set()
    ordered = sorted(problem["programs"], key=lambda p: (p["queue_place"], p["key"]))
    for p in ordered:
        before = room.clone_for_trial()
        row = fill_program(problem, p, room, fresh_logins=fresh)
        if row["state"] == "starting":
            used = cost_accounts(p, room) if p.get("can_act", True) else set()
            if not p.get("start"):
                why = f"{p['words']}: missing start arguments (launch mode, authority and model)"
                row.update(state="waiting", lines=0, seats={}, role_seats={}, logins={}, why=why)
                needs.append(why)
                room = before
                fresh.pop(p["key"], None)
            elif used & started:
                row.update(state="waiting", lines=0, seats={}, why="one start per pool has already been offered this look")
                room = before
                fresh.pop(p["key"], None)
            else:
                started.update(used)
        rows.append(row)
        if p.get("preview_only"):
            row["preview_only"] = True
            room = before
            fresh.pop(p["key"], None)
        for kind, blocks in (("ladder", p["ladders"]), ("role", p.get("role_overrides", {}))):
            for name, block in blocks.items():
                if not block.get("strict") and not block.get("seats") and block.get("roles"):
                    needs.append(f"{p['words']}: Dan's lists leave no admitted seat for " +
                                 (name if kind == "role" else ", ".join(block["roles"])))
        if p["rule"].get("pause") == "cap":
            needs.append(f"{p['words']}: {p['rule']['why']}")
    # Extras only after all buckets have been offered and no queued program can use the pool.
    available = extras_pools(problem, room, rows)
    raised = set()
    for p in ordered:
        row = next(r for r in rows if r["key"] == p["key"])
        cut = set(p["rule"].get("throttle_accounts", []))
        refused = cut - available.keys()
        if (refused and p["state"] == row["state"] == "running" and
                row["lines"] == p["current"]["lines"] - 1):
            reasons = []
            for account in sorted(refused):
                own = [w for w in problem["windows"] if w["account"] == account and dated(w)]
                if not own or any(landing(w, problem["now"]) is None for w in own):
                    reason = "its landing is unknown"
                elif any(not unfilled(w, problem["now"], problem["language"]["defaults"]["unfilled"])
                         for w in own):
                    reason = "it has no unfilled room"
                else:
                    reason = "queued work has first use of its room"
                reasons.append(f"{account}: {reason}")
            row["why"] += "; Extras cannot keep that line (" + "; ".join(reasons) + ")"
            covered = sorted(cut & available.keys())
            if covered:
                row["why"] += ("; unused " + ", ".join(covered) +
                               " room would cover only its own overrun, not " + ", ".join(sorted(refused)))
        if (not cut or not cut <= available.keys() or p["state"] != "running" or
                row["state"] != "running" or p.get("hard") or p.get("hold_lines") is not None or
                row["lines"] != p["current"]["lines"] - 1 or p["current"]["lines"] > p["max_lines"] or
                forced_accounts(p, problem["windows"]) or
                forbidden_assignments(p, p["current"])):
            continue
        # This keeps work already running, not a new fit or a new commitment.
        # A missing price or an unmeasured prior is not a fifth reason to cut it.
        row.update(allocation_fields(p["current"]))
        row.update(extras_accounts=sorted(cut), extras_restored=True)
        measured = all(w.get("basis") == "measured" for account in cut for w in available[account])
        row["why"] = ("Extras: " + ", ".join(sorted(cut)) +
                      " is unfilled and nothing queued can use its " +
                      ("measured" if measured else "recorded") +
                      f" room; keeps {row['lines']} running lines on its current cast")
        full = cost_profile(p, row, problem["windows"])
        known = cost_profile(p, row, problem["windows"], trusted=True)
        if any(sum(mu for mu, _ in parts) > sum(mu for mu, _ in known.get(wid, []))
               for wid, parts in full.items()):
            row["why"] += "; some seat rates are unmeasured, so their forecast cannot cut existing work"
        if not p.get("preview_only"):
            reserve_current(room, p, row, complete=True)
        fresh.pop(p["key"], None)  # Retained seats are not fresh login advice.
        raised.add(p["key"])
    for account, windows in available.items():
        # A preview gets its own explanation but never takes this account's
        # single Extras offer away from an acting program.
        for p in sorted(ordered, key=lambda entry: not entry.get("preview_only", False)):
            if (p["state"] != "running" or p.get("hard") or p.get("hold_lines") is not None or
                    p["key"] in raised or p["rule"].get("lines", 0) < p["current"]["lines"]):
                continue
            row = next(r for r in rows if r["key"] == p["key"])
            if row["state"] != "running" or row["lines"] >= p["max_lines"]:
                continue
            if account not in program_accounts(p, problem["windows"]):
                continue
            more = copy.deepcopy(p)
            more["rule"]["lines"] = row["lines"] + 1
            trial = FillRoom(problem)
            # Refill every other program, including its cap slots and login.
            for other in rows:
                if other["key"] != p["key"] and other["lines"]:
                    other_program = next(item for item in problem["programs"] if item["key"] == other["key"])
                    if not other_program.get("preview_only"):
                        reserve_current(trial, other_program, other)
            candidate_fresh = {}
            candidate = fill_program(problem, more, trial, extra={account}, fresh_logins=candidate_fresh)
            before_cost = cost_profile(p, row, problem["windows"])
            after_cost = cost_profile(p, candidate, problem["windows"])
            uses_room = any(w["account"] == account and
                            sum(mu for mu, _ in after_cost.get(w["id"], [])) >
                            sum(mu for mu, _ in before_cost.get(w["id"], []))
                            for w in problem["windows"])
            if candidate["lines"] > row["lines"] and candidate["seats"] and uses_room:
                candidate["why"] = "Extras: nothing queued can use the unfilled room; its bucket is a ceiling, not a reservation"
                candidate["extras_accounts"] = [account]
                if p.get("preview_only"):
                    candidate["preview_only"] = True
                rows[rows.index(row)] = candidate
                raised.add(p["key"])
                if p.get("preview_only"):
                    continue
                room = trial
                fresh[p["key"]] = candidate_fresh.get(p["key"], {})
                break
        current = [w for w in windows if not window_stale(w, problem["now"])]
        if current:
            amount = sum(max(0, problem["language"]["defaults"]["aim"] * w["limit"] - (w["used"] or 0))
                         for w in current[:1])
            needs.append(f"{account}: {amount:.4g} {current[0]['unit']} of room would expire; nothing queued can use it")
    for row in rows:
        if row.get("extras_accounts"):
            p = next(p for p in problem["programs"] if p["key"] == row["key"])
            row.update(extras_context(problem, p, row))
    waiting = [{"key": r["key"], **r["wait"]} for r in rows if r["wait"]]
    events = [(r["wait"]["until"], f"{r['words']}'s {r['wait']['reason'].replace('_', ' ')} wait ends",
               r["wait"]["for"]) for r in rows if r["wait"] and
              number(r["wait"].get("until")) and r["wait"]["until"] > problem["now"]]
    for row in rows:
        for w in problem["windows"]:
            if (w["id"] not in row.get("binding_windows", []) or
                    not number(w.get("resets_at")) or w["resets_at"] <= problem["now"] or
                    window_stale(w, problem["now"]) or
                    (row.get("wait") or {}).get("until") == w["resets_at"]):
                continue
            change = ("its wait can be reconsidered" if row.get("wait") else
                      "its line limit is reconsidered")
            events.append((w["resets_at"], f"{w['account']}'s {w.get('period') or w['kind']} bucket resets"
                           f" → {row['words']}: {change}", "this window bound its last choice"))
    next_at = min((event[0] for event in events), default=None)
    next_event = ({"at": next_at,
                   "what": "; ".join(dict.fromkeys(e[1] for e in events if e[0] == next_at)),
                   "why": "; ".join(dict.fromkeys(e[2] for e in events if e[0] == next_at))}
                  if next_at is not None else None)
    pools = []
    from oc_allocator_cockpit import _landing_basis
    for w in problem["windows"]:
        if not dated(w):
            continue
        projected = landing(w, problem["now"])
        pools.append({"account": w["account"], "used": w.get("used"), "lands": projected or [None, None],
                       "lands_basis": _landing_basis(w, problem["now"]),
                       "next_reset": w["resets_at"],
                       "state": pool_state(w, problem["now"], problem["language"]["defaults"]),
                      "binding": w["id"], "basis": w.get("basis"), "expiring": None})
    if fresh_logins is not None:
        fresh_logins.update(fresh)
    return {"schema": "seat-allocation/2", "look": problem["now"], "mode": "dry_run", "decider": "greedy",
            "inputs_sha256": digest(problem),
            "headline": summary_headline(rows, needs),
            "next_change": next_event,
            "pools": pools, "programs": rows, "waiting": waiting, "due_next": [],
            "needs_you": needs, "options": [], "actions": [], "notes": []}


def summary_headline(rows, needs):
    running = sum(row["state"] == "running" or row["state"] == "starting" and not row.get("preview_only")
                  for row in rows)
    waiting = sum(row["state"] in {"waiting", "paused", "held", "halted", "planned_running"} for row in rows)
    return f"{running} running, {waiting} waiting · " + (f"{len(needs)} needs you" if needs else "nothing needs you")


# @beacon[
#   id=oc-allocator-loop@compose_steer,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Composes the one locked display line by converting the §6.8 change dictionary into a typed DirectiveRecord and its ordered seat rungs and delegating strictly one-way to engine.alloc.render.compose_steer; nothing parses the result back, so the prose is never authority.,
# ]
def compose_steer(change):
    """Canonical §6.8 change dictionary rendered strictly one-way as a typed directive.

    Required keys: verb, words, program, why, look (UTC minute string).
    Optional keys: lines, held_by_dan, seats (role expression -> agent rows),
    audit_level, conductor, until, sensitive. An omitted field means unchanged.
    The returned text is display only: the Allocator's directive row is the record.
    """
    from engine.alloc.models import DirectiveRecord, DirectiveSeat
    from engine.alloc.render import compose_steer as render_steer
    seats, rank = [], 0
    for roles, rows in sorted((change.get("seats") or {}).items()):
        for row in (rows if isinstance(rows, list) else [rows]):
            if not isinstance(row, dict) or not row.get("agent"):
                continue
            seats.append(DirectiveSeat(role_or_ladder=str(roles), rank_order=rank,
                                       agent=str(row["agent"]), slot_count=int(row.get("lines") or 1)))
            rank += 1
    if change.get("conductor"):
        seats.append(DirectiveSeat(role_or_ladder="conductor", rank_order=rank,
                                   agent=str(change["conductor"]), slot_count=1))
    why = str(change.get("why") or "")
    if change.get("sensitive") is not None:
        why += " sensitive: " + json.dumps(change["sensitive"], ensure_ascii=True, sort_keys=True,
                                           separators=(",", ":"))
    directive = DirectiveRecord(
        verb=str(change["verb"]), program=str(change.get("program") or ""), why=why,
        has_lines=1 if "lines" in change else 0, lines=change.get("lines"),
        lines_held_by_dan=1 if change.get("held_by_dan") else 0,
        has_audit_level=1 if change.get("audit_level") else 0, audit_level=change.get("audit_level"),
        has_seats=1 if seats else 0,
        has_wait=1 if change.get("until") else 0, wait_reason=str(change.get("until") or ""))
    return render_steer(directive, seats)


def _launch(arguments, text=None):
    """One command seam: existing JSON reader or Stage 1's text runner.

    Tests replace this one function. There is no alternate steer/launch sender.
    """
    if text is None:
        return importlib.import_module("oc_allocator")._launch(arguments, 120)
    actuation = importlib.import_module("allocator_actuation")
    return actuation._invoke(arguments, text)


def can_act(state, p):
    return (state["mode"] == "acting" and not state.get("frozen") and
            ("*" in state["acting_on"] or p["key"] in state["acting_on"] or p["words"] in state["acting_on"] or
             p.get("program") in state["acting_on"] or
             state.get("programs", {}).get(p["key"], {}).get("started_root") in state["acting_on"]))


def allocation_fields(row):
    return {k: copy.deepcopy(row.get(k)) for k in
            ("lines", "seats", "role_seats", "audit_level", "final_audit", "logins")} | (
                {"sensitive": copy.deepcopy(row["sensitive"])} if "sensitive" in row else {})


def seat_value(row, p, hours):
    """Busy-rate accepted value for payback; speed and expiry never trade a tier."""
    factors = {}
    for ladder, assigned in row.get("seats", {}).items():
        assigned = assigned if isinstance(assigned, list) else [assigned]
        block = p["ladders"].get(ladder, {})
        total = 0
        count = 0
        for seat in assigned:
            q = next((s["q"] for s in block.get("seats", []) if s["seat"] == seat.get("seat")), 1)
            weight = seat.get("lines", 1)
            total += q * weight
            count += weight
        value = total / count if count else 1
        factors[ladder] = value if ladder == "implementers" else 1 - block.get("exposure", 1) * (1 - value)
    audit_q = next((a["q"] for a in p["audit_levels"] if a["level"] == row.get("audit_level")), 1)
    option = next((o for o in p["options"] if o["audit_level"] == row.get("audit_level")), None)
    accepted = (option["accepted_per_line_hour"] /
                importlib.import_module("oc_allocator_demand").applied_duty(p)
                if option is not None and "accepted_per_line_hour" in option else 1)
    return hours * row.get("lines", 0) * accepted * audit_q * math.prod(factors.values())


def seat_choices(value):
    return {(ladder, seat["agent"], seat["seat"]) for ladder, selected in (value or {}).items()
            for seat in (selected if isinstance(selected, list) else [selected])}


# @beacon[
#   id=oc-allocator-loop@keep_stable,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Holds funded seat role and audit changes through the same stand and payback test without re-deciding native dormant choices; existing permission and forced-limit exceptions remain.,
# ]
def keep_stable(row, p, cfg, now, *, windows=(), period0=None):
    """Hold funded audits like seats; the solver alone owns dormant publication."""
    current = p["current"]
    if period0 is not None and period0["primary_hours"] == 0:
        return row
    hours = (period0 or {}).get("seat_hours", {})
    dormant_seats = ({name: copy.deepcopy(chosen) for name, chosen in row["seats"].items()
                      if not any(hours.get(name, {}).values())} if period0 is not None else {})
    dormant_roles = ({name: copy.deepcopy(chosen) for name, chosen in row.get("role_seats", {}).items()
                      if not any(hours.get(f"role:{name}", {}).values())} if period0 is not None else {})
    audit_removed = (current.get("audit_level") is not None and
                     current["audit_level"] not in {a["level"] for a in p["audit_levels"]} and
                     p["care"] != "strict" and not p.get("audit_strict"))
    if forbidden_assignments(p, current):
        return row
    funded_seats = {name: chosen for name, chosen in row["seats"].items() if name not in dormant_seats}
    funded_roles = {name: chosen for name, chosen in row.get("role_seats", {}).items() if name not in dormant_roles}
    seat_changed = (bool(seat_choices(funded_seats) - seat_choices(current.get("seats"))) or
                    bool(seat_choices(funded_roles) - seat_choices(current.get("role_seats"))))
    audit_changed = row.get("audit_level") != current.get("audit_level") and not audit_removed
    forced = row["state"] == "paused" or bool(forced_accounts(p, windows, row, now=now))
    restore_seats = seat_changed and bool(current.get("seats"))
    if (restore_seats or audit_changed) and row["state"] == "running":
        since = current.get("since")
        stand = number(since) and now - since < cfg["seat_stand_hours"] * 3600
        gain = seat_value(row, p, cfg["seat_stand_hours"]) - seat_value(current, p, cfg["seat_stand_hours"])
        if not forced and (stand or gain <= cfg["kappa_line_hours"]):
            if restore_seats:
                row["lines"] = min(row["lines"], max(1, current["lines"]) if
                                   p["state"] == "running" else current["lines"])
                row["seats"] = fit_line_counts(current["seats"], row["lines"])
                row["role_seats"] = copy.deepcopy(current.get("role_seats") or {})
                row["seats"].update(dormant_seats)
                row["role_seats"].update(dormant_roles)
            if not audit_removed:
                row["audit_level"] = current.get("audit_level")
            row["why"] += "; its seat choice stands until the six-hour stand and payback test allow a change"
    return row


# @beacon[
#   id=oc-allocator-loop@change_for,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Formats the surviving seat and audit changes through the one steer grammar; an unknown dormant audit sends no field and sensitive payload semantics stay unchanged. A planned launch, Dan's Program Core pause and an unread program state send no steer at all.,
# ]
def change_for(row, p, now):
    """Expand the surviving choices; an unknown audit is not a requested change."""
    before = p["current"]
    change = {"verb": "run", "program": p.get("program") or p["key"], "words": p["words"],
              "why": row["why"], "look": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M")}
    permission_wait = row["state"] == "waiting" and bool(forbidden_assignments(p, before))
    if row.get("core_paused") or row["state"] in {"starting", "held", "halted", "not_on_queue", "planned_running"} or (
            row["state"] == "waiting" and not permission_wait):
        return None
    if row["state"] == "paused" or permission_wait:
        change["verb"] = "pause"
        wait = row["wait"]
        change["until"] = (datetime.fromtimestamp(wait["until"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                           if number(wait.get("until")) else wait["for"])
        if "sensitive" in row:
            change["sensitive"] = copy.deepcopy(row["sensitive"])
        return change
    if row["lines"] != before.get("lines") or p.get("wait"):
        change["lines"] = row["lines"]
        if p.get("hold_lines") is not None:
            change["held_by_dan"] = True
    seats = {}
    for ladder, chosen in row["seats"].items():
        block = p["ladders"].get(ladder, {})
        roles = [role for role in block.get("roles", []) if role not in row.get("role_seats", {})]
        if block.get("strict") or chosen == before.get("seats", {}).get(ladder):
            # The parent choice may be unchanged, but its coverage is not.
            # A strict parent restores only the withdrawn role to its cast.
            roles = [role for role in roles if role in before.get("role_seats", {}) and
                     role not in p.get("role_overrides", {})]
        if not roles:
            continue
        chosen = chosen if isinstance(chosen, list) else [chosen]
        conductor = any(str(r).casefold() == "conductor" for r in roles)
        if conductor:
            change["conductor"] = chosen[0]["agent"]
        else:
            seats[", ".join(roles)] = [{k: s[k] for k in ("agent", "lines") if k in s} for s in chosen]
    if seats:
        change["seats"] = seats
    for role, chosen in row.get("role_seats", {}).items():
        block = p.get("role_overrides", {}).get(role, {})
        if block.get("strict") or chosen == before.get("role_seats", {}).get(role):
            continue
        if str(role).casefold() == "conductor":
            change["conductor"] = chosen[0]["agent"]
        else:
            change.setdefault("seats", {})[role] = [{k: s[k] for k in ("agent", "lines") if k in s} for s in chosen]
    if (row.get("audit_level") is not None and row["audit_level"] != before.get("audit_level") and
            p["care"] != "strict" and not p.get("audit_strict")):
        change["audit_level"] = row["audit_level"]
    if "sensitive" in row and (
            row["sensitive"] != before.get("sensitive") or
            set(change) - {"verb", "program", "words", "why", "look"}):
        change["sensitive"] = copy.deepcopy(row["sensitive"])
    return change if set(change) - {"verb", "program", "words", "why", "look"} else None


def delivered_fields(row, p):
    """Keep strict choices and an omitted sensitive field unchanged at delivery."""
    after, current = allocation_fields(row), p["current"]
    if "sensitive" not in row and "sensitive" in current:
        after["sensitive"] = copy.deepcopy(current["sensitive"])
    for ladder, block in p["ladders"].items():
        if block.get("strict"):
            if ladder in current["seats"]:
                after["seats"][ladder] = copy.deepcopy(current["seats"][ladder])
            else:
                after["seats"].pop(ladder, None)
    after["seats"] = fit_line_counts(after["seats"], after["lines"])
    for role, block in p.get("role_overrides", {}).items():
        if block.get("strict"):
            if role in current.get("role_seats", {}):
                after["role_seats"][role] = copy.deepcopy(current["role_seats"][role])
            else:
                after["role_seats"].pop(role, None)
    if p["care"] == "strict" or p.get("audit_strict"):
        after["audit_level"] = current.get("audit_level")
    return after


def semantic_action(kind, key, after, arguments):
    return digest({"kind": kind, "key": key, "after": after, "arguments": arguments})


def _decoded(value, default):
    """One stored JSON field as its value, tolerating a reader that hands back the encoded text."""
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return value


def _serving_lines(row):
    """One queue row's serving line count from its typed line columns."""
    for name in ("lines_fixed", "lines_max", "lines_min"):
        value = row.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
    return 0


def _directive_memory(seats):
    """A directive's rungs as the loop's per-role seat choices, in fill order.

    ``role_or_ladder`` is a role expression, not a ladder name, so it lands in ``role_seats``; the ladder
    choices themselves are re-observed from the live sessions by ``observe``.
    """
    by_ladder, by_role = {}, {}
    for seat in sorted(seats or (), key=lambda row: int(row.get("rank_order") or 0)):
        label = str(seat.get("role_or_ladder") or "")
        if not label or label == "conductor":
            continue
        agent = seat.get("agent")
        chosen = {"agent": agent, "seat": agent, "lines": int(seat.get("slot_count") or 1)}
        for role in (part.strip() for part in label.split(",")):
            if role:
                by_role[role] = chosen
    return by_ladder, by_role


# @beacon[
#   id=oc-allocator-loop@load_loop_state,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Rebuild loop control fields and per-program working memory from Room reads of engine.sqlite3 (alloc_look_state, alloc_queue, effective alloc_directives); swallows Room.open() exceptions into initial_state() as if a first look.,
# ]
def _load_loop_state(store=None):
    """The loop's own state, read from engine.sqlite3 through Room; absent storage is a first look."""
    from engine.room import Room
    own = store is None
    if own:
        try:
            room = Room.open()
        except Exception:  # noqa: BLE001 — an absent store is a first look, not a failure
            return initial_state()
    else:
        room = Room.over(store)
    try:
        loop = room.allocator_loop_state().get("data") or {}
        look = loop.get("look") or {}
        queue = (room.allocator_queue().get("data") or {}).get("items") or []
        effective = {row.get("program"): row for row in
                     (room.allocator_directives(disposition="effective", limit=200).get("data") or {})
                     .get("items") or []}
    finally:
        if own:
            room.store.close()
    state = initial_state()
    state.update(
        mode=look.get("loop_mode") or "dry_run",
        frozen=bool(look.get("loop_frozen")),
        acting_on=[str(item) for item in _decoded(look.get("acting_on"), []) or []],
        last_look_id=look.get("last_look_id"),
        last_look_at=look.get("look_at"),
        chatgpt_edge_anchor=look.get("chatgpt_edge_anchor"),
        chatgpt_edge_reset_at=look.get("chatgpt_edge_reset_at"),
        login_stands=dict(_decoded(look.get("login_stands"), {}) or {}),
        spend_cursor={"at": look.get("spend_cursor_at"),
                      "started_at": look.get("spend_started_at"),
                      "seen": dict(_decoded(look.get("spend_seen"), {}) or {})})
    for row in queue:
        key = row.get("program") or row.get("queue_key")
        if not key:
            continue
        seats, role_seats = _directive_memory((effective.get(row.get("program")) or {}).get("seats") or ())
        state["programs"][key] = {
            "queue_key": row.get("queue_key"), "program": row.get("program"),
            "state": row.get("state") or "queued", "lines": _serving_lines(row),
            "seats": seats, "role_seats": role_seats, "audit_level": row.get("audit_level"),
            "since": row.get("stand_since") or 0, "last_steer_at": row.get("last_steer_at") or 0,
            "line_change_at": row.get("line_change_at") or 0,
            "line_credit_initialized": bool(row.get("line_credit_initialized")),
            "start_attempted": bool(row.get("start_attempted")),
            "started_root": row.get("started_root"),
            "pinned_until": row.get("pinned_until"),
            "pinned_directive_id": row.get("pinned_directive_id"),
            "window_ledger": copy.deepcopy(row.get("window_ledger") or {}),
            "demand_exposure": copy.deepcopy(row.get("demand_exposure") or []),
            "credit_hours": {}, "line_credit_hours": {}, "cap_spend": {},
            "logins": {}, "previous_allocation": None}
    return state


def _action_seat_change(after, before):
    """The shared seat/audit stand transition, under the journal's existing index name."""
    return bool(seat_choices(after.get("seats")) - seat_choices(before.get("seats")) or
                seat_choices(after.get("role_seats")) - seat_choices(before.get("role_seats")) or
                after.get("audit_level") != before.get("audit_level"))


def _action_from_actuation(row, directives):
    """One allocator action as the loop's action dictionary, rebuilt from its recorded actuation."""
    kind = row.get("kind")
    action = {"id": row.get("actuation_id"), "kind": kind, "key": row.get("subject"),
              "words": "", "program": None, "at": row.get("at") or 0, "attempted": True,
              "credit_at_change": copy.deepcopy(row.get("credit_at_change") or {}),
              "line_credit_at_change": copy.deepcopy(row.get("line_credit_at_change") or {}),
              "edge_anchor": row.get("edge_anchor"), "pool": row.get("pool") or "",
              "decision_sequence": row.get("decision_sequence") or 0, "wait": None, "before": None}
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    action["why"] = str(detail.get("why") or "the recorded decision kept no reason")
    raw_mode = detail.get("loop_mode") or row.get("mode") or "live"
    action["mode"] = "acting" if raw_mode == "live" else raw_mode
    action.setdefault("selected", row.get("selected_account") or "")
    action.setdefault("target", row.get("target_account") or "")
    action.setdefault("decision_kind", row.get("decision_kind") or "")
    if row.get("submission_state") in ("planned", "not_sent", "skipped"):
        action["receipt"] = {"delivery_state": "not sent"}
        return action
    if kind == "steer":
        directive = directives.get(row.get("directive_id")) or {}
        after = {}
        if directive.get("has_lines"):
            after["lines"] = directive.get("lines")
        if directive.get("has_audit_level"):
            after["audit_level"] = directive.get("audit_level")
        _ladders, role_seats = _directive_memory(directive.get("seats") or ())
        if role_seats:
            after["role_seats"] = role_seats
        action["after"] = after
        action["line_changed"] = bool(row.get("line_changed"))
        action["seat_changed"] = bool(row.get("seat_changed"))
        action["receipt"] = {"delivery_state": {
            "policy_committed": "pending", "mail_delivered": "delivered", "mail_failed": "failed",
            "applied": "delivered", "superseded": "delivered"}.get(row.get("application_state"), "unknown"),
            "message_id": row.get("message_id")}
    elif kind == "start":
        action["real_attempt"] = True
        action["started_root"] = row.get("started_root")
        action["receipt"] = {"delivery_state": "pending"}
    elif kind == "login_switch":
        action["decision_kind"] = row.get("decision_kind") or ""
        action["selected"] = row.get("selected_account")
        action["target"] = row.get("target_account")
        if isinstance(detail.get("outcome"), dict) and detail["outcome"].get("status"):
            action["outcome"] = copy.deepcopy(detail["outcome"])
        action["receipt"] = {"delivery_state": "pending"}
    if kind in ("login_notice", "overhead_notice"):
        action["decision_kind"] = row.get("decision_kind") or detail.get("decision_kind") or ""
        action["selected"] = row.get("selected_account") or detail.get("selected")
        action["target"] = row.get("target_account") or detail.get("target")
        action["decision_action_id"] = detail.get("decision_action_id")
        action["why"] = detail.get("why") or ""
    if kind == "manager_notice":
        action["notice_schema"] = detail.get("notice_schema") or "allocator-manager-notice/1"
        action["sequence"] = detail.get("sequence") or row.get("batch_sequence") or 0
        action["recommendations"] = copy.deepcopy(detail.get("recommendations") or {})
    return action


# @beacon[
#   id=oc-allocator-loop@attempted_actions,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Read up to 500 recent alloc_actuations joined to alloc_directives from engine.sqlite3 to replay prior starts, steers, login switches and notices; swallows Room/query exceptions into [].,
# ]
def attempted_actions(directory, *, allocator=None):
    """Every recorded allocator action, oldest first, read through Room; absent storage is an empty list."""
    from engine.room import Room
    store = getattr(allocator, "store", None)
    own = store is None
    if own:
        try:
            room = Room.open()
        except Exception:  # noqa: BLE001 — no look has ever run: nothing was attempted
            return []
    else:
        room = Room.over(store)
    try:
        rows = (room.allocator_actuations(limit=500).get("data") or {}).get("items") or []
        directives = (room.allocator_directives(limit=500).get("data") or {}).get("items") or []
    except Exception:  # noqa: BLE001 — an unreadable store attempts nothing
        return []
    finally:
        if own:
            room.store.close()
    by_id = {row.get("directive_id"): row for row in directives}
    actions = [_action_from_actuation(row, by_id) for row in rows]
    return sorted(actions, key=lambda action: (action.get("at") or 0, str(action.get("id"))))


# @beacon[
#   id=oc-allocator-loop@reconcile_actions,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Recovers intentions, login edges and Manager memory from the recorded action list; a steer restores the credit baselines and the line-change time only when its persisted line_changed says it changed lines, starts the shared stand only when its persisted seat_changed says it changed seats or audit, a definite not-sent steer changes nothing and a recorded start keeps its root.,
# ]
def reconcile_actions(state, actions):
    """Recover exact replay fields from the recorded actions without scanning historical looks."""
    for action in sorted(actions, key=lambda a: (a["at"], a["id"])):
        if action["kind"] == "manager_notice":
            remember_manager_notice(state, action)
            continue
        if action["kind"] not in {"steer", "start"}:
            if (state["mode"] == "acting" and not state.get("frozen") and
                    action["kind"] == "login_switch" and action["at"] >
                    max(state.get("last_look_at") or 0, state.get("chatgpt_edge_reset_at") or 0)
                    and number(action.get("edge_anchor"))):
                state["chatgpt_edge_anchor"] = action["edge_anchor"]
            continue
        if action["kind"] == "steer" and action.get("receipt", {}).get("delivery_state") == "not sent":
            continue
        p = state["programs"].setdefault(action["key"], {})
        if action["kind"] == "steer" and action["at"] >= (p.get("last_steer_at") or 0):
            after = action.get("after") or {}
            if "line_changed" in action:
                line_changed = bool(action["line_changed"])
            else:
                line_changed = "lines" in after and p.get("lines") != after["lines"]
            if line_changed and not (p.get("line_change_at") or 0) > action["at"]:
                p["credit_at_last_change"] = copy.deepcopy(
                    action.get("credit_at_change", p.get("credit_hours", {})))
                p["line_credit_at_last_change"] = copy.deepcopy(
                    action.get("line_credit_at_change", p.get("line_credit_hours", {})))
                p["line_change_at"] = action["at"]
            seat_changed = (bool(action["seat_changed"]) if "seat_changed" in action
                            else _action_seat_change(after, p))
            if seat_changed:
                p["since"] = action["at"]
            if action.get("before") is not None:
                p["previous_allocation"] = copy.deepcopy(action["before"])
            p.update(copy.deepcopy(after))
            p["last_steer_at"] = action["at"]
            p["wait"] = copy.deepcopy(action.get("wait"))
            p["last_action_id"] = action["id"]
        if action["kind"] == "start" and action.get("real_attempt"):
            p["start_attempted"] = True
            root = action.get("started_root")
            if root:
                p["started_root"] = root


# @beacon[
#   id=oc-allocator-loop@record_action,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Record one attempted action on the look's own audit projection and append its exact result afterward, without retrying or changing what is recorded; the persisted write-ahead authority for the effect itself is the Allocator's own actuation row.,
# ]
def record_action(record, path, action, *, execute):
    """Append the intent, perform its one external effect, then append the exact receipt."""
    record["actions"].append(action)
    if not execute:
        return action
    try:
        result = _launch(action["arguments"], action.get("text", ""))
    except Exception as exc:
        result = {"exit_code": None, "stdout": "", "stderr": "", "error": str(exc)}
    action["result"] = result
    if action["kind"] in {"steer", "login_notice", "overhead_notice", "manager_notice"}:
        try:
            action["receipt"] = importlib.import_module("allocator_actuation")._steer_receipt(result, True)
        except (ImportError, KeyError):
            action["receipt"] = {"delivery_state": "unknown", "error": "receipt unavailable; never resend"}
    return action


def started_root(action):
    if action.get("result", {}).get("exit_code") != 0:
        return None
    if action.get("program"):
        return action["program"]
    from oc_receipt import read_receipt
    receipt = read_receipt(action.get("result", {}).get("stdout", ""))
    root = receipt.get("root") if isinstance(receipt, dict) else None
    return root if isinstance(root, str) and root else None


# @beacon[
#   id=oc-allocator-loop@pool_login_room,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads room to the ninety-five-percent line after p90 standing commitments and in-flight work; keeps scoped watches and the hard wall separate without consulting burn forecasts.,
# ]
def pool_login_room(problem, room, account, *, seat=None, new_work=None):
    """Read p90 committed and in-flight room, never a recent-burn forecast."""
    now, cfg = problem["now"], problem["language"]["defaults"]
    windows = [w for w in problem["windows"] if w["account"] == account]
    label = account.split(":", 1)[1]
    reset = min((w["resets_at"] for w in windows if dated(w)), default=None)
    blockers, positive, readings = [], False, []
    for w in windows:
        if window_stale(w, now):
            positive = True              # Unmeasured room never refuses new work.
            continue
        if scoped_window(w) and (seat is None or not window_scope_matches(w, seat)):
            continue
        wid = w["id"]
        if number(w.get("used")) and number(w.get("limit")):
            groups = [parts for (_program, window), parts in room.own.items() if window == wid]
            standing = combined_p90([(sum(mu for mu, _ in parts), combined_p90(parts, .5))
                                     for parts in groups], .25)
            high = room.external_committed.get(wid, 0) + max(standing, room.used.get(wid, 0))
            wall_room = cfg["hard_cap"] * w["limit"] - (
                w["used"] + w.get("in_flight_p90", 0) + high + reserve(w, now))
            if wall_room <= 0:
                blockers.append((0, f"{label} reached its hard cap on {wid} after in-flight work, commitments and reserve"))
            if not dated(w) and w["used"] >= cfg["window_watch"] * w["limit"]:
                blockers.append((1, f"{label} is on {cfg['window_watch']:.0%} window watch on {wid}"))
            if not dated(w):
                end = problem["periods"][0]["end"]
                if rolling_peak(w, room.used.get(wid, 0), now, end) >= w["limit"]:
                    blockers.append((0, f"{label} has no pool room in the rolling limit {wid}"))
        if dated(w) and number(w.get("used")) and number(w.get("limit")):
            mean_new = (new_work or {}).get(wid, 0)
            mean_new = mean_new if number(mean_new) else 0
            available = cfg["aim"] * w["limit"] - w["used"] - reserve(w, now) - (
                w.get("in_flight_p90", 0) + high + mean_new)
            readings.append({"window": wid, "standing_mean": room.used.get(wid, 0),
                             "standing_p90": high, "in_flight_p90": w.get("in_flight_p90", 0),
                             "new_work_mean": mean_new, "room_to_aim": available, "unit": w["unit"]})
            if available <= 0:
                blockers.append((2, f"{label} has no pool room to its {cfg['aim']:.0%} line in {wid}"
                                 " after p90 standing, in-flight and new work"))
            else:
                positive = True
    available = positive and not blockers
    expiry = login_expiry(windows, account)
    reason = (f"{label} has pool room" if available else
              min(blockers, default=(3, f"{label} has no readable positive pool room"))[1])
    return {"account": account, "label": label, "available": available,
            "expiry": expiry, "reset": expiry if available and math.isfinite(expiry) else reset, "reason": reason,
            "aim": cfg["aim"], "readings": readings, "unknown_standing": copy.deepcopy(room.standing_unknowns)}


# @beacon[
#   id=oc-allocator-loop@apply_login_stands,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Records Claude stands for decider comparison and ChatGPT physical room for fleet selection; an account paced-line overrun or a six-hour stand never moves or holds the ChatGPT fleet.,
# ]
def apply_login_stands(problem, state, running):
    """Prepare login stability and native room constraints for the decider.

    An observed external switch starts its stand at the first look that sees it;
    a journalled successful switch records its exact time. Unknown choice age
    does not invent a fresh stand. Login-only moves need no seat-value payback.
    Claude's stand is resolved by held and unheld period-zero placements in
    decide; a full continuous line is not the solver's definition of a line cap.
    """
    now, cfg, windows = problem["now"], problem["language"]["defaults"], problem["windows"]
    _targets, readings = pool_login_targets(problem)
    memory = state.setdefault("login_stands", {})
    details = problem.setdefault("login_stability", {})
    measured_accounts = {w["account"] for w in windows if w.get("basis") == "measured" and
                         not window_stale(w, now)}
    def close(account, text, *, reason="login_room", bindings=()):
        own = list(bindings) or [w["id"] for w in windows if w["account"] == account and dated(w)]
        ends = [w["resets_at"] for w in windows if w["id"] in own and number(w.get("resets_at"))]
        for p in problem["programs"]:
            if account not in program_accounts(p, windows):
                continue
            rule = p["rule"]
            rule["hard"] = sorted(set(rule.get("hard", [])) | {account})
            rule.setdefault("closed_routes", {}).setdefault(account, {
                "reason": reason, "until": min(ends, default=problem["periods"][0]["end"]),
                "binding_windows": own, "why": text})
            rule["binding_windows"] = sorted(set(rule.get("binding_windows", [])) | set(own))
            if text not in rule.get("why", ""):
                rule["why"] = "; ".join(filter(None, [rule.get("why"), text]))
    for pool, field in (("claude", "claude_default_for_new_work"), ("chatgpt", "chatgpt_active")):
        accounts = sorted(a for a in readings if a.startswith(pool + ":"))
        if not accounts:
            continue
        # These are the same committed/in-flight readings as the hard wall,
        # against the existing paced aim. Unknown room still never refuses.
        for account in accounts:
            reading = readings[account]
            if account in measured_accounts and reading["readings"] and not reading["available"]:
                close(account, reading["reason"])
        selected = running.get(field)
        if selected is None:
            continue
        observed = memory.setdefault(pool, {"selected": selected, "since": None})
        if observed.get("selected") != selected:
            observed.update(selected=selected, since=now)
        account = f"{pool}:{selected}"
        since = observed.get("since")
        until = since + cfg["seat_stand_hours"] * 3600 if number(since) else None
        if pool == "chatgpt":
            # The actual unheld plan supplies the new-work term in decide.
            # Never use an account's paced share as a fleet switch threshold.
            problem.setdefault("chatgpt_fleet", {})["selected"] = account
            details[pool] = {
                "selected": selected, "since": since, "until": until,
                "held": False, "forced": not readings.get(account, {}).get("available", True),
                "why": f"ChatGPT stays on {selected} while its coming-period fleet work fits its 95% line; "
                       "a switch moves every running GPT session"}
            continue
        own = [w for w in windows if w["account"] == account and not window_stale(w, now)]
        ahead = [w for w in own if (window_ahead(w, now, cfg["aim"]) or 0) > cfg["wait_hours"]]
        forced = None
        if (account in measured_accounts and account in readings and readings[account]["readings"] and
                not readings[account]["available"]):
            forced = readings[account]["reason"]
        elif ahead:
            forced = f"{account} is ahead of its own paced line; new work overflows to another permitted login"
            close(account, forced, reason="login_line", bindings=[w["id"] for w in ahead])
        elif any(account in p["rule"].get("watch", []) + p["rule"].get("hard", [])
                 for p in problem["programs"] if account in active_accounts(p, windows)):
            forced = f"{account}'s own line, hard cap or window watch forces new work to move"
            close(account, forced, reason="login_line")
        if pool == "claude" and account in readings and number(until) and now < until:
            details[pool] = {
                "selected": selected, "since": since, "until": until, "held": True, "forced": False,
                "why": f"{account} keeps its six-hour login stand until {login_reset(until)}",
                "comparison_accounts": [a for a in accounts if a != account],
                "limit_why": forced}
            continue
        held = not forced and account in readings and number(until) and now < until
        reason = forced or (f"{account} keeps its six-hour login stand until {login_reset(until)}"
                            if held else "the login stand has elapsed or its age is not recorded; the plan chooses")
        details[pool] = {"selected": selected, "since": since, "until": until,
                         "held": bool(held), "forced": bool(forced), "why": reason}
        for p in problem["programs"]:
            if held:
                p["rule"]["hard"] = sorted(set(p["rule"].get("hard", [])) |
                    {a for a in accounts if a != account})
            if (held or forced) and account in program_accounts(p, windows) and reason not in p["rule"].get("why", ""):
                p["rule"]["why"] = "; ".join(filter(None, [p["rule"].get("why"), reason]))
    return problem


# @beacon[
#   id=oc-allocator-loop@pool_login_targets,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads physical aim-room targets with all standing GPT calls projected on each candidate; Claude remains a reference reading and ChatGPT selection also includes the actual coming-period plan.,
# ]
def pool_login_targets(problem, *, seat=None):
    """Read reference aim-room targets; these never override the period-zero plan."""
    room = FillRoom(problem)
    fleet = ChatGPTFleet(problem)
    states = {account: pool_login_room(problem,
        FillRoom(problem, chatgpt_account=account) if fleet.enabled and account in fleet.accounts else room,
        account, seat=seat) for account in sorted({
        w["account"] for w in problem["windows"] if w["pool"] in {"claude", "chatgpt"}})}
    targets = {}
    for pool in ("claude", "chatgpt"):
        eligible = [row for account, row in states.items() if account.startswith(pool + ":") and row["available"]]
        if eligible:
            targets[pool] = min(eligible, key=lambda row: (row["expiry"], row["label"]))["label"]
    return targets, states


def login_reset(reset):
    from oc_allocator_cockpit import _when
    return _when(round(reset)) if number(reset) else "an unreadable reset time"


# @beacon[
#   id=oc-allocator-loop@login_pool_reason,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Explains the plan-selected login and its new-work hours with labelled resets; keeps aim-room readings as reference facts rather than a selector or expiry wall.,
# ]
def login_pool_reason(pool, selected, target, states, *, planned_work=None, decider=None):
    """Explain a plan choice, or the reference mean-room comparison when read alone."""
    chosen = states[f"{pool}:{target}"]
    if pool == "chatgpt" and planned_work is not None:
        if selected == target:
            return (f"it has room to its 95% line before its reset at {login_reset(chosen['reset'])}, "
                    "and a switch moves every running GPT session")
        current = states.get(f"{pool}:{selected}")
        return (f"{current['reason'] if current else 'the current login is unreadable'}; "
                f"{target} has the earliest reset with room for the coming period's fleet work "
                f"and resets at {login_reset(chosen['reset'])}, "
                "and a switch moves every running GPT session")
    if planned_work is not None:
        work = planned_work[target]
        why = f"the {decider or 'decider'} period-0 plan selects {pool}:{target} for {work:.6g} new seat-hours"
        if pool == "claude":
            why += "; it carries the most new Claude work, ties by earliest reset"
        why += f"; {target} resets at {login_reset(chosen['reset'])}"
        current = states.get(f"{pool}:{selected}")
        if selected != target and current:
            why += f"; {selected} resets at {login_reset(current['reset'])}"
            if not current["available"]:
                why += f"; {current['reason']}"
        why += f"; reference pool reading: {chosen['reason']} (the plan, not this reading, selects the login)"
        return why
    target_words = (f"{target} has pool room to its {chosen.get('aim', .95):.0%} line after mean standing work"
                    f" and resets at {login_reset(chosen['reset'])}")
    current = states.get(f"{pool}:{selected}")
    if selected == target:
        others = [row for account, row in states.items() if account.startswith(pool + ":") and
                  row["available"] and row["label"] != target]
        later = "; ".join(f"{row['label']} resets at {login_reset(row['reset'])}"
                          for row in sorted(others, key=lambda row: (row["expiry"], row["label"])))
        return target_words + ", the earliest reset with pool room" + ("; " + later if later else "")
    if current is None:
        return f"{selected} has no readable pool-room window; {target_words}"
    if not current["available"]:
        return f"{current['reason']}; {selected} resets at {login_reset(current['reset'])}; {target_words}"
    current_words = f"{selected}, which has pool room and resets at {login_reset(current['reset'])}"
    if chosen["expiry"] < current["expiry"]:
        return f"{target_words}, before {current_words}"
    return f"{target_words}; {current_words} has the same expiry, so {target} wins the label tie"


# @beacon[
#   id=oc-allocator-loop@chatgpt_period_edge,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Anchors ChatGPT edges at the first acting look using the compiled period grid; detects crossed fixed edges and either account's reset from both readings without drifting.,
# ]
def chatgpt_period_edge(problem, state, last):
    now = problem["now"]
    acting = state["mode"] == "acting" and not state.get("frozen") and bool(state.get("acting_on"))
    if not acting:
        state["chatgpt_edge_anchor"] = None
        state["chatgpt_edge_reset_at"] = now
        return False
    anchor = state.get("chatgpt_edge_anchor")
    if not number(anchor):
        state["chatgpt_edge_anchor"] = now
        return True
    previous = state.get("last_look_at", anchor)
    step = problem["language"]["defaults"]["period_grid_hours"][0] * 3600
    if math.floor((now - anchor) / step) > math.floor((previous - anchor) / step):
        return True
    windows = problem["windows"] + last.get("problem", {}).get("windows", [])
    return any(w.get("pool") == "chatgpt" and dated(w) and previous < w["resets_at"] <= now
               for w in windows)


def login_arguments(pool, label):
    args = [f"{pool}_accounts", "use", label, "--json"]
    if pool == "chatgpt":
        # Two proofs, each with two catalog passes and cleanup, plus activation
        # and inventory: 2 * (2 * 10 + 60 + 5) + 30 + 35 = 235 s.
        # Lock contention remains bounded by the existing 300 s outer runner.
        args += ["--timeout", "10", "--probe-timeout", "60"]
    return args


def login_detail(text, payload=None, *, limit=750):
    """Public words only; raw command output stays verbatim in the action log."""
    secrets = set()
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if isinstance(child, str) and ("credential" in key.casefold() or key.casefold() == "id"):
                    secrets.add(child)
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(payload)
    text = str(text)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email omitted]", text)
    text = re.sub(r"\b(?:cred(?:ential)?[_-])[A-Za-z0-9_-]+", "[credential omitted]", text,
                  flags=re.IGNORECASE)
    text = re.sub(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b",
                  "[credential omitted]", text)
    text = re.sub(r"(?<![\w/])(?:[A-Za-z]:[\\/]|~?/|\\\\)[^\s;,]+", "[path omitted]", text)
    return " ".join(text.split())[:limit]


# @beacon[
#   id=oc-allocator-loop@login_outcome,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Classifies each account command from its exit and one JSON document only; timeouts malformed replies and unverified rollback remain uncertain and public details omit private identifiers.,
# ]
def login_outcome(pool, result, *, target=None):
    detail = result.get("error") or result.get("stderr") or "the command did not report a confirmed outcome"
    if result.get("timed_out"):
        return {"status": "uncertain", "detail": login_detail(detail)}
    try:
        data = json.loads(result.get("stdout", ""),
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (ValueError, TypeError):
        return {"status": "uncertain", "detail": "command output was not one JSON document; see the action log"}
    if not isinstance(data, dict):
        return {"status": "uncertain", "detail": "command output was not a JSON object; see the action log"}
    raw_detail = data.get("error") if pool == "claude" else data.get("detail")
    detail = login_detail(raw_detail or detail, data)
    code = result.get("exit_code")
    status = "uncertain"
    if data.get("phase") == "uncertain":
        return {"status": status, "detail": detail or "the command reported an uncertain outcome"}
    account = data.get("account")
    reported = account.get("label") if pool == "claude" and isinstance(account, dict) else (
        data.get("label") if pool == "chatgpt" else None)
    if target is not None and reported is not None and reported != target:
        return {"status": status, "detail": "the command reported a different login; see the action log"}
    if pool == "claude" and data.get("action") == "default_only":
        if (code == 0 and isinstance(data.get("changed"), bool) and data.get("restarted") is False
                and isinstance(data.get("account"), dict) and data["account"].get("label") is not None):
            status = "switched" if data["changed"] else "already selected"
            detail = "new work only; running sessions stay on their login"
        elif code == 1 and isinstance(data.get("error"), str):
            status = "refused"
    elif pool == "chatgpt":
        phase = data.get("phase")
        if (code == 0 and data.get("ok") is True and phase == "confirmed"
                and isinstance(data.get("attempted"), bool)):
            status = "switched" if data["attempted"] else "already selected"
        elif code == 1 and data.get("ok") is False:
            if phase == "uncertain" or data.get("restored") is False:
                status = "uncertain"
            elif phase in {"failed", "conflict"} and data.get("attempted") is False:
                status = "refused"
            elif phase == "changed" or data.get("restored") is True or phase is None:
                status = "failed"
    return {"status": status, "detail": detail or "see the command's result in the action log"}


def login_line(action, outcome=None):
    from oc_allocator_cockpit import _when
    pool, selected, target = action["pool"], action["selected"], action["target"]
    subject = "new Claude work" if pool == "claude" else "ChatGPT"
    command = shlex.join(["bash", "scripts/oc.sh", *login_arguments(pool, target)])
    if action["decision_kind"] == "recommendation":
        what = f"Would switch {subject} {selected} → {target}: {action['mode'].replace('_', ' ')}, nothing run"
        end = ("; the allocator would do it at its first acting look; the Manager is approved to carry it out "
               f"on Dan's behalf: {command}")
    else:
        outcome = outcome or action.get("outcome") or login_outcome(pool, action.get("result", {}), target=target)
        status = outcome["status"]
        words = status if status in {"switched", "already selected"} else (
            "outcome unknown: " + outcome["detail"] if status == "uncertain" else
            status + ": " + outcome["detail"])
        heading = "New Claude work" if pool == "claude" else "ChatGPT"
        what = f"{heading} {selected} → {target}: {words}"
        end = "" if status in {"switched", "already selected"} else f"; the Manager may run: {command}"
    at = _when(action["at"])
    return login_detail(f"{what}; why: {action['why']}{end}; look {at}.", limit=1400)


def login_notice_problem(record, notice):
    receipt = notice.get("receipt", {})
    if receipt.get("delivery_state") not in {"delivered", "acknowledged", "pending", "queued", "accepted"}:
        result = notice.get("result", {})
        detail = login_detail(result.get("error") or result.get("stderr") or result.get("stdout")
                              or receipt.get("error") or "no confirmed Manager receipt")
        line = f"{notice['pool']} Manager notice was not confirmed: {detail}; never resent"
        if line not in record["allocation"]["needs_you"]:
            record["allocation"]["needs_you"].append(line)


def manager_notice(record, path, notice):
    """Collect a current recommendation; only flush_manager_notices may send it."""
    pending = record.setdefault("manager_recommendations", {})
    # A look clock is provenance, not a changed recommendation.
    text = re.sub(r"; look (?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC|"
                  r"[A-Za-z]{3} \d\d [A-Za-z]{3} \d\d:\d\d \S+)\.$", ".", notice["text"])
    signature = notice.get("signature")
    if signature is None and notice["kind"] == "login_notice":
        signature = {key: notice.get(key) for key in
                     ("pool", "selected", "target", "decision_kind", "mode")}
        if notice["decision_kind"] == "switch":
            signature["outcome"] = notice.get("outcome")
    if signature is None:
        signature = {"text": text}
    notice = {**notice, "text": text, "signature": {"kind": notice["kind"], "value": signature},
              "pool": notice.get("pool", "allocator"), "attempted": False}
    pending[notice["key"]] = notice
    record_action(record, path, notice, execute=False)


def remember_manager_notice(state, action):
    """Recover the complete attempted set from its write-ahead batch record."""
    if action.get("notice_schema") != "allocator-manager-notice/1":
        return
    old = state.get("last_manager_notice")
    old = old if isinstance(old, dict) and old.get("schema") == "allocator-manager-notice/1" else {}
    order = lambda row: (row.get("at", -math.inf), row.get("sequence", 0), row.get("id", ""))
    if order(action) >= order(old):
        state["last_manager_notice"] = {
            "schema": "allocator-manager-notice/1",
            **{key: copy.deepcopy(action.get(key)) for key in
               ("id", "at", "sequence", "recommendations", "receipt", "result")}}


def _manager_decision_line(notice):
    """Keep the move and its owned command even if the display explanation was clipped."""
    text = notice["text"]
    if notice["kind"] == "login_notice":
        decision = text.partition("; why: ")[0]
        if notice.get("decision_kind") == "recommendation":
            command = shlex.join(["bash", "scripts/oc.sh",
                                  *login_arguments(notice["pool"], notice["target"])])
            return decision + "; approved: " + command + "."
        for marker, label in (
                ("; the Manager is approved to carry it out on Dan's behalf: ", "; approved: "),
                ("; the Manager may run: ", "; the Manager may run: ")):
            if marker in text:
                return decision + label + text.rpartition(marker)[2]
        return decision.rstrip(".") + "."
    if notice["kind"] == "overhead_notice":
        return text.replace(" with line-independent spend; no implementer line is cut for it", "", 1)
    return text


# @beacon[
#   id=oc-allocator-loop@manager_notice_text,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Composes the existing Manager batch unchanged when it fits the steer owner's cap; otherwise keeps whole decision lines and owner-built approved commands before the full-look path with an exact count of any overflow.,
# ]
def manager_notice_text(record, path, groups):
    """Budget the actual pre-label steer text, not its later sender wrapper.

    Full recommendation objects remain in the journal and look. Login
    commands come from login_arguments even if a long display explanation
    already displaced them. Only an overlong batch uses decision-first
    wording and the record pointer; if even the decision list overflows,
    keep its whole prefix and count the remaining lines rather than cutting
    one or sending a second message.
    """
    from oc_allocator_cockpit import _local_times
    from oc_steer import MANAGER_CAP

    header = f"Seat allocator · {record['allocation']['mode'].replace('_', ' ')} · recommendations changed"
    lines = [header]
    for heading, keys, entries in groups:
        if keys:
            lines.append(heading + ":")
            lines.extend("- " + entries[key]["text"] for key in keys)
    text = _local_times("\n".join(lines))
    if len(text) <= MANAGER_CAP:
        return text

    decisions = [(heading, _local_times(_manager_decision_line(entries[key])))
                 for heading, keys, entries in groups for key in keys]
    kept = len(decisions)
    while True:
        lines = [header]
        previous_heading = None
        for heading, decision in decisions[:kept]:
            if heading != previous_heading:
                lines.append(heading + ":")
                previous_heading = heading
            lines.append("- " + decision)
        if kept < len(decisions):
            lines.append(f"{len(decisions) - kept} more decision lines in the full look record.")
        lines.append(f"Full look record: {path}")
        text = "\n".join(lines)
        if len(text) <= MANAGER_CAP or kept == 0:
            return text
        kept -= 1


# @beacon[
#   id=oc-allocator-loop@flush_manager_notices,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reports new Conductor overruns after two looks or a five-percent bucket margin and clears them after two hours of observed recovery; other kinds keep two looks and the single length-budgeted batch is never resent unchanged.,
# ]
def flush_manager_notices(record, path, state, history=(), *, crash=None, write=None, look_id=None,
                          next_slot=None, now=None):
    """Hold Conductor recovery for two hours before the once-only batch sender.

    Lumpy reload spend can jump across any useful bucket margin in one look.
    New overruns retain their existing two-look or five-percent notice; only
    their clearance must remain observed for two hours. A returning overrun
    cancels that recovery candidate without changing allocation or spend.
    """
    for action in history:
        if action["kind"] == "manager_notice":
            remember_manager_notice(state, action)
    last = state.get("last_manager_notice")
    last = last if isinstance(last, dict) and last.get("schema") == "allocator-manager-notice/1" else {}
    previous = last.get("recommendations")
    previous = previous if isinstance(previous, dict) else {}
    observed = record.get("manager_recommendations", {})
    current = copy.deepcopy(previous)
    prior = state.get("manager_notice_candidates")
    if prior is None or prior.get("schema") != "allocator-manager-candidates/1":
        prior = _manager_candidates(write) if write is not None else {"items": {}}
    prior = prior if prior.get("schema") == "allocator-manager-candidates/1" else {"items": {}}
    pending = {}
    now = record["look"]
    for key in sorted(observed.keys() | previous.keys()):
        target, old = observed.get(key), previous.get(key)
        signature = target.get("signature") if target else None
        if signature == (old.get("signature") if old else None):
            continue
        candidate = (prior.get("items") or {}).get(key) or {}
        count = 1
        since = now
        if candidate and candidate.get("signature") == signature:
            before = prior.get("look")
            if before == now:
                count = candidate["count"]
                since = candidate.get("since", before)
            elif number(before) and now > before:
                count = candidate["count"] + 1
                since = candidate.get("since", before)
        kind = (target or old or {}).get("kind")
        margin = (record.get("manager_notice_margins", {}).get(key) or {}).get(
            "new" if target else "clear")
        recovery = kind == "overhead_notice" and target is None
        beyond_margin = kind == "overhead_notice" and not recovery and number(margin) and margin >= .05
        settled = count >= 2 and (not recovery or now - since >= 2 * 3600)
        if settled or beyond_margin:
            if target:
                current[key] = copy.deepcopy(target)
            else:
                current.pop(key, None)
        else:
            pending[key] = {"signature": copy.deepcopy(signature), "count": count}
            if recovery:
                pending[key]["since"] = since
    state["manager_notice_candidates"] = {
        "schema": "allocator-manager-candidates/1", "look": now, "items": pending}
    record["manager_notice_pending"] = copy.deepcopy(pending)
    new = sorted(current.keys() - previous.keys())
    changed = sorted(key for key in current.keys() & previous.keys()
                     if current[key]["signature"] != previous[key].get("signature"))
    cleared = sorted(previous.keys() - current.keys())
    attempted = last
    if new or changed or cleared:
        sequence = (last.get("sequence") or 0) + 1
        text = manager_notice_text(record, path, (
            ("New", new, current), ("Changed", changed, current), ("Cleared", cleared, previous)))
        action = {
            "id": digest({"recommendations": {key: value["signature"] for key, value in current.items()},
                          "previous": last.get("id"), "sequence": sequence}),
            "kind": "manager_notice", "key": "manager:recommendations", "pool": "allocator",
            "words": "Manager recommendations update", "at": record["look"], "sequence": sequence,
            "notice_schema": "allocator-manager-notice/1", "recommendations": copy.deepcopy(current),
            "changes": {"new": new, "changed": changed, "cleared": cleared},
            "text": text, "summary": text,
            "arguments": ["steer", "--manager", "--allocator", "--writes", "--file", "-", "--record"],
            "attempted": True}
        record_action(record, path, action, execute=True)
        remember_manager_notice(state, action)
        if write is not None:
            try:
                write.record_actuation(
                    actuation_id=action["id"], look_id=look_id, slot=next_slot(), kind="manager_notice",
                    subject="manager:recommendations", mode="live", submission_state="sent",
                    application_state="applied", batch_sequence=sequence,
                    detail={"notice_schema": "allocator-manager-notice/1", "sequence": sequence,
                            "recommendations": copy.deepcopy(current),
                            "receipt": copy.deepcopy(action.get("receipt") or {})}, now=now)
            except Exception:  # noqa: BLE001 — the look record still carries the batch
                pass
        attempted = state["last_manager_notice"]
        if crash:
            crash("after_manager_notice")
    # Per-item cockpit diagnostics and paragraphs keep the shared send's outcome.
    covered = False
    for notice in observed.values():
        reported = current.get(notice["key"])
        matches = reported and reported["signature"] == notice["signature"]
        notice["hysteresis_pending"] = not matches
        notice["receipt"] = copy.deepcopy(attempted.get("receipt") or {}) if matches else {}
        notice["result"] = copy.deepcopy(attempted.get("result") or {}) if matches else {}
        notice["sent_this_look"] = notice["key"] in new + changed
        if matches:
            covered = True
            login_notice_problem(record, notice)
    if not covered and attempted.get("id"):
        login_notice_problem(record, {**attempted, "pool": "allocator"})


# @beacon[
#   id=oc-allocator-loop@login_notice,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Collects the current labelled login recommendation for the shared Manager batch; individual recommendation ids never cause a separate send; records the covering login_notice actuation, mapping the loop's acting mode onto SQL live (dry_run otherwise) while keeping loop_mode and the redacted outcome in detail.,
# ]
def login_notice(record, path, action, known_ids, history=(), *, write=None, look_id=None,
                 next_slot=None, now=None):
    ident = "notice:" + action["id"]
    line = login_line(action)
    notice = {**{key: action[key] for key in
                 ("pool", "selected", "target", "decision_kind", "mode", "why")},
              "id": ident, "kind": "login_notice", "key": "manager:login:" + action["pool"],
              "decision_action_id": action["id"], "decision_sequence": action.get("decision_sequence", 0),
              "outcome": (action.get("outcome") or
                          login_outcome(action["pool"], action.get("result", {}), target=action["target"])
                          if action["decision_kind"] == "switch" else None),
              "words": "Manager login notice", "at": record["look"], "text": line, "summary": line,
              "arguments": ["steer", "--manager", "--allocator", "--writes", "--file", "-", "--record"],
              "attempted": True}
    manager_notice(record, path, notice)
    known_ids.add(ident)
    if write is not None:
        try:
            write.record_actuation(
                actuation_id=ident, look_id=look_id, slot=next_slot(), kind="login_notice",
                subject="login:" + str(action.get("pool") or ""),
                mode="live" if action.get("mode") in ("acting", "live") else "dry_run",
                submission_state="sent", application_state="applied",
                pool=str(action.get("pool") or ""), selected_account=str(action.get("selected") or ""),
                target_account=str(action.get("target") or ""),
                decision_kind=action.get("decision_kind") or "",
                decision_sequence=action.get("decision_sequence") or 0,
                covered_actuation_id=(action["id"] if action.get("decision_kind") != "recommendation"
                                      else None),
                detail={"key": notice["key"], "why": action.get("why") or "",
                        "decision_action_id": action["id"], "selected": action.get("selected"),
                        "target": action.get("target"), "decision_kind": action.get("decision_kind"),
                        "loop_mode": action.get("mode") or "acting",
                        "outcome": copy.deepcopy(notice.get("outcome"))},
                now=now)
        except Exception:  # noqa: BLE001 — the switch itself is already recorded
            pass
    return notice


def program_has_live_session(key, compiled_root, saved, running):
    """Share the exposure writer's key, compiled-root and started-root test."""
    roots = {key, compiled_root, saved.get("started_root")}
    return any(session.get("program") and session.get("program") in roots
               for session in running.get("sessions", []))


# @beacon[
#   id=oc-allocator-loop@perform_overhead_notices,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Publishes every historical balance margin but recommends only live programs with a current independent seat on the overrun account; the shared batch keeps its existing hysteresis and delivery.,
# ]
def perform_overhead_notices(record, path, problem, history, last, *, running, state, compiled_roots):
    """Keep history visible; recommend moving only a live program's current seat."""
    comparisons = record["overhead_comparisons"] = {}
    windows = {w["id"]: w for w in problem["windows"]}
    for p in problem["programs"]:
        balances = {}
        for balance in p["rule"].get("overhead_balances", []):
            if number(balance.get("bucket_hours")) and balance["bucket_hours"] > 0:
                balances.setdefault(balance["account"], []).append(
                    balance["balance_hours"] / balance["bucket_hours"])
        for account, fractions in balances.items():
            key = "manager:overhead:" + p["key"] + ":" + account
            record.setdefault("manager_notice_margins", {})[key] = {
                "new": max(-value for value in fractions), "clear": min(fractions),
                "basis": "fraction of the one-day credit bucket since the allocation baseline"}
        if not program_has_live_session(
                p["key"], compiled_roots.get(p["key"]), state["programs"].get(p["key"], {}), running):
            continue
        causes = {}
        for cause in p["rule"].get("overhead_overruns", []):
            # The rule keeps its history fallback and canonical decision inputs.
            # An empty history asks the same projection for current seats only.
            seats = overrun_seats(p, windows[cause["window"]], problem["windows"], {})
            if not seats:
                continue
            combined = causes.setdefault(cause["account"], {**cause, "seats": []})
            combined["seats"] = sorted(set(combined["seats"]) | set(seats))
        for cause in causes.values():
            key = "manager:overhead:" + p["key"] + ":" + cause["account"]
            signature = {"seats": sorted(cause["seats"]), "mode": record["allocation"]["mode"]}
            comparisons[key] = signature
            line = (f"{p['words']}: {cause['account']} Conductor {', '.join(signature['seats'])} "
                    "overruns its bucket with line-independent spend; no implementer line is cut for it; "
                    "the Manager can move that Conductor seat")
            if line not in record["allocation"]["needs_you"]:
                record["allocation"]["needs_you"].append(line)
            text = ("Recommendation in " + record["allocation"]["mode"].replace("_", " ") + ": " + line + ".")
            notice = {"id": digest({"key": key, "signature": signature}),
                      "kind": "overhead_notice", "key": key, "words": "Manager Conductor spend notice",
                      "pool": cause["account"], "at": record["look"], "signature": signature,
                      "decision_kind": "recommendation",
                      "text": text, "summary": text, "attempted": True}
            manager_notice(record, path, notice)


# @beacon[
#   id=oc-allocator-loop@planned_login_work,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads expected busy period-zero seat-hours for the selector and stand comparison; only primary hours carry applied duty including role overrides and preview fleet work, and every forecast seat-hours key is the typed (seat, account) pair.,
# ]
def planned_login_work(problem, allocation, fresh_logins):
    """Use expected busy primary hours beside unchanged support and Conductor hours.

    Every forecast seat-hours key is the typed ``(seat, account)`` pair.
    """
    work = {"claude": {}, "chatgpt": {}}
    programs = {p["key"]: p for p in problem["programs"]}
    forecasts = allocation.get("solver", {}).get("forecasts", {})
    for row in allocation["programs"]:
        if (row.get("preview_only") or row.get("lines", 0) <= 0 or
                row["state"] not in {"running", "starting"}):
            continue
        fresh = fresh_logins.get(row["key"], {})
        p = programs.get(row["key"])
        duty = importlib.import_module("oc_allocator_demand").applied_duty(p or {})
        first = next(iter(forecasts.get(row["key"], [])), None)
        for pool, label in fresh.items():
            if pool not in work or row.get("logins", {}).get(pool) != label:
                continue
            account = f"{pool}:{label}"
            if first is not None:
                primary = {"implementers"} | {
                    "role:" + role for role, block in (p or {}).get("role_overrides", {}).items()
                    if block.get("ladder") == "implementers"}
                hours = sum(value * (duty if name in primary else 1)
                            for name, cells in first.get("seat_hours", {}).items()
                            for (_route_seat, route_account), value in cells.items() if route_account == account)
            else:
                p = programs.get(row["key"])
                hours = 0
                if p:
                    duration = (problem["periods"][0]["end"] - problem["now"]) / 3600
                    for ladder, chosen, block, roles in allocation_groups(p, row):
                        for seat in chosen if isinstance(chosen, list) else [chosen]:
                            if any(route["account"] == account for route in
                                   routes_for(p, ladder, problem["windows"], block)
                                   if route["seat"] == seat.get("seat")):
                                hours += duration * work_factor(p, row, ladder, seat, roles) * (
                                    duty if ladder == "implementers" else 1)
            if hours > 0:
                work[pool][label] = work[pool].get(label, 0) + hours
    fleet = ChatGPTFleet(problem)
    if fleet.enabled:
        standing = allocation.get("solver", {}).get("standing_profiles", {})
        for p in problem["programs"]:
            if not p.get("preview_only") or p.get("state") != "running":
                continue
            profiles = standing.get(p["key"], {})
            account = next((w["account"] for w in fleet.windows
                            if any(r.get("mean", 0) > 0 for r in profiles.get(w["id"], []))), None)
            account = account or problem.get("chatgpt_fleet", {}).get("account") or \
                problem.get("chatgpt_fleet", {}).get("selected")
            if not account:
                continue
            duration = (problem["periods"][0]["end"] - problem["now"]) / 3600
            hours = 0
            duty = importlib.import_module("oc_allocator_demand").applied_duty(p)
            for ladder, chosen, block, roles in allocation_groups(p, p["current"]):
                for seat in chosen if isinstance(chosen, list) else [chosen]:
                    if any(route["pool"] == "chatgpt" for route in routes_for(
                            p, ladder, problem["windows"], block) if route["seat"] == seat.get("seat")):
                        hours += duration * work_factor(p, p["current"], ladder, seat, roles) * (
                            duty if ladder == "implementers" else 1)
            if hours > 0:
                label = account.split(":", 1)[-1]
                work["chatgpt"][label] = work["chatgpt"].get(label, 0) + hours
    choices = {}
    for pool, amounts in work.items():
        if amounts:
            choices[pool] = min(amounts, key=lambda label: (
                -amounts[label], login_expiry(problem["windows"], f"{pool}:{label}"), label))
    return work, choices


# @beacon[
#   id=oc-allocator-loop@perform_login_switches,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Follows the shared fresh-work selector and explains real stand consequences; preserves reserve notes ChatGPT edges switch journals and Manager dedupe.,
# ]
def perform_login_switches(record, path, problem, running, state, history, last, fresh_logins, hard, crash=None,
                           *, write=None, look_id=None, snapshot=None, next_slot=None, now=None):
    """Select fresh work with the same owner used by the login stand comparison.

    Each recurrence has its own instance id, so a prior week's notice cannot
    suppress this week's move. The same live decision is still never retried.
    """
    allocation, now = record["allocation"], problem["now"]
    acting = state["mode"] == "acting" and not state.get("frozen") and bool(state.get("acting_on"))
    edge = chatgpt_period_edge(problem, state, last)
    record["chatgpt_edge_anchor"] = state.get("chatgpt_edge_anchor")
    known = {action["id"] for action in history}
    known.update(item["id"] for action in history if action["kind"] == "manager_notice"
                 for item in action.get("recommendations", {}).values())
    latest = {}
    for action in sorted(history, key=lambda a: (a["at"], a.get("decision_sequence", 0), a["id"])):
        if (action["kind"] == "login_switch" or
                action["kind"] == "login_notice" and action.get("decision_kind") == "recommendation"):
            latest[action["pool"]] = action
    # A crash can leave a written switch without its Manager notice. Complete
    # only that notice, never the switch, even if the live selection has moved.
    for action in history:
        if action["kind"] == "login_switch" and "notice:" + action["id"] not in known:
            if ("notice:" + action["id"] not in known and
                    (action.get("outcome") or
                     login_outcome(action["pool"], action.get("result", {}), target=action["target"]))["status"]
                    not in {"switched", "already selected"}):
                record["allocation"]["needs_you"].append(login_line(action))
            login_notice(record, path, action, known, history, write=write, look_id=look_id,
                         next_slot=next_slot, now=now)
    _reference_targets, pool_states = pool_login_targets(problem)
    pool_states.update(problem.get("chatgpt_fleet", {}).get("readings", {}))
    work, choices = planned_login_work(problem, allocation, fresh_logins)
    for window in problem["windows"]:
        daily = window.get("reserve_per_day", 0)
        if window["pool"] != "claude" or not daily:
            continue
        account = window["account"]
        note = f"Your Claude reserve: {daily:g} points a day on {account} for this look."
        target = choices.get("claude")
        if target and account != f"claude:{target}":
            note += f" A switch of new work moves it to claude:{target} from the next look; no extra solve."
        allocation["notes"].append(note)
        for row in allocation.get("pools", []):
            if row.get("binding") == window["id"]:
                row["reserve_per_day"] = daily
    unknown = {key: names for value in pool_states.values()
               for key, names in value.get("unknown_standing", {}).items()}
    for key, names in sorted(unknown.items()):
        words = next((p["words"] for p in problem["programs"] if p["key"] == key), key)
        note = f"{words}: standing seat identity is unmeasured for {', '.join(names)}; no consumption is invented"
        if note not in allocation["notes"]:
            allocation["notes"].append(note)
    for pool, field in (("claude", "claude_default_for_new_work"), ("chatgpt", "chatgpt_active")):
        previous = latest.get(pool)
        comparison = {"selected": running.get(field), "target": choices.get(pool),
                       "planned_seat_hours": copy.deepcopy(work[pool]),
                       "decision": "switch" if acting else "recommendation",
                       "latest_action": previous["id"] if previous else None,
                       "accounts": {account: {**copy.deepcopy(value),
                                              "expiry": value["expiry"] if number(value["expiry"]) else None}
                                    for account, value in pool_states.items()
                                    if account.startswith(pool + ":")}}
        record.setdefault("login_comparisons", {})[pool] = comparison
        if pool not in choices:
            subject = "New Claude work" if pool == "claude" else "ChatGPT"
            allocation["notes"].append(
                f"{subject} has no fresh period-0 work selected by the decider; no switch decided")
            continue
        selected, target = running.get(field), choices[pool]
        if selected is None:
            allocation["notes"].append(f"{pool}: selected login is unreadable; no switch decided and nothing paused")
            continue
        why = login_pool_reason(pool, selected, target, pool_states,
                                planned_work=work[pool], decider=allocation.get("decider"))
        if pool in problem.get("login_stability", {}):
            why += "; " + problem["login_stability"][pool]["why"]
        if selected == target:
            subject = "New Claude work" if pool == "claude" else "ChatGPT"
            allocation["notes"].append(f"{subject} stays on {selected}: {why}.")
            continue
        capped = f"chatgpt:{selected}" in hard
        if pool == "chatgpt" and acting and not (edge or capped):
            allocation["notes"].append(
                f"ChatGPT {selected} → {target}: waits for a period edge or the active account's hard cap; why: {why}; no switch this look")
            continue
        kind = "switch" if acting else "recommendation"
        same = previous is not None and (
            previous["selected"], previous["target"], previous["decision_kind"]) == (selected, target, kind)
        observed = last.get("login_comparisons", {}).get(pool, {})
        completed_after = previous is not None and (
            previous["at"] < last.get("look", -math.inf) or
            observed.get("latest_action") == previous["id"])
        if same and completed_after and (
                observed.get("selected") is not None and observed["selected"] != selected or
                observed.get("target") is not None and observed["target"] != target or
                observed.get("decision") is not None and observed["decision"] != kind):
            same = False
        sequence = previous.get("decision_sequence", 0) if same else (
            previous.get("decision_sequence", 0) + 1 if previous else 1)
        if same:
            ident = (previous["id"] if kind == "switch" else
                     previous.get("decision_action_id") or previous["id"].removeprefix("notice:"))
        else:
            decision = digest({"pool": pool, "selected": selected, "target": target, "decision": kind})
            ident = digest({"decision": decision, "sequence": sequence,
                            "previous": previous["id"] if previous else None})
        if pool == "chatgpt" and (edge or not acting):
            why += "; a period edge" if acting else "; the first acting look is a period edge"
        action = {"id": ident, "kind": "login_switch", "key": f"login:{pool}", "pool": pool,
                  "words": "new Claude work" if pool == "claude" else "ChatGPT",
                  "selected": selected, "target": target, "decision_kind": kind,
                  "mode": allocation["mode"] if acting else "frozen" if state.get("frozen") else "dry_run",
                  "why": why, "at": now, "text": "",
                  "edge_anchor": state.get("chatgpt_edge_anchor"),
                  "decision_sequence": sequence,
                  "arguments": login_arguments(pool, target), "attempted": True}
        if acting:
            if not same:
                action["arguments"] = login_arguments(pool, target)
                action["result"] = _witnessed_effect(
                    write, kind="login_switch", subject=f"login:{pool}", program=None, look_id=look_id,
                    slot=next_slot(), arguments=list(action["arguments"]), snapshot=snapshot, now=now,
                    pool=pool, selected_account=str(selected), target_account=str(target),
                    decision_kind="switch", decision_sequence=sequence,
                    edge_anchor=state.get("chatgpt_edge_anchor"), actuation_id=ident,
                    why=why, loop_mode=action["mode"])
                record_action(record, path, action, execute=False)
                known.add(ident)
                if crash:
                    crash("after_login_switch")
            else:
                action = previous
            outcome = action.get("outcome") or login_outcome(pool, action.get("result", {}), target=target)
            if outcome["status"] in {"switched", "already selected"}:
                state.setdefault("login_stands", {})[pool] = {"selected": target, "since": action["at"]}
            action["outcome"] = outcome
            line = login_line({**action, "why": why, "at": now}, outcome)
            if same:
                at = login_reset(action["at"])
                line += f" Prior attempt at {at}; not run again."
            allocation["notes"].append(line)
            if outcome["status"] not in {"switched", "already selected"}:
                allocation["needs_you"].append(line)
        else:
            allocation["notes"].append(login_line(action))
        login_notice(record, path, action, known, history, write=write, look_id=look_id,
                     next_slot=next_slot, now=now)
        comparison["latest_action"] = action["id"] if acting else "notice:" + action["id"]


def plain_paragraph(allocation, actions, state):
    """Keep every proposal and notice fact while projecting human timestamps locally."""
    from oc_allocator_cockpit import _local_times
    steers = [a for a in actions if a["kind"] == "steer"]
    starts = [a for a in actions if a["kind"] == "start" and not a.get("dry_run")]
    dry = state["mode"] == "dry_run" or state.get("frozen") or not state.get("acting_on")
    recommended = [a for a in actions if a["kind"] in {"login_notice", "overhead_notice"} and
                   a.get("sent_this_look", a.get("attempted", False)) and
                   a.get("decision_kind") == "recommendation" and
                   a.get("receipt", {}).get("delivery_state") in
                   {"delivered", "acknowledged", "pending", "queued", "accepted"}]
    logins = sum(a["kind"] == "login_notice" for a in recommended)
    overhead = len(recommended) - logins
    recommendations = "one login recommendation" if logins == 1 else f"{logins} login recommendations"
    if overhead:
        fixed = "one Conductor spend recommendation" if overhead == 1 else f"{overhead} Conductor spend recommendations"
        recommendations = recommendations + " and " + fixed if logins else fixed
    cleared_update = any(a["kind"] == "manager_notice" and
                         a.get("receipt", {}).get("delivery_state") in
                         {"delivered", "acknowledged", "pending", "queued", "accepted"}
                         for a in actions)
    if not recommended and cleared_update:
        recommendations = "one recommendations update"
        recommended = True
    lead = (f"Only {recommendations} went to the Manager; "
            "no login was switched and no program was launched." if dry and recommended else
            "This is a dry run: nothing was sent or launched.") if dry else (
        "Only the programs you named may act; every other proposal stays a dry run.")
    plans = [f"{a['words']}: {a.get('why', 'its queue turn fits the room')}" for a in steers + starts]
    login_lines = [line for line in allocation["notes"] if
                   line.startswith(("Would switch ", "New Claude work ", "ChatGPT "))]
    text = lead + (" I would change " + "; ".join(plans) + "." if dry and plans else
                   " The proposed changes are " + "; ".join(plans) + "." if plans else
                   "" if login_lines else " I would keep the current work as it is; no new change fits this look.") + (
                    " " + " ".join(login_lines) if login_lines else "")
    return _local_times(text)


def fallback_render(allocation, state, programs):
    """One thin landing surface, replaced by G4.render as soon as it exists."""
    mode = ("frozen" if state.get("frozen") else "dry run" if state["mode"] == "dry_run" else
            "acting on all" if "*" in state["acting_on"] else "acting on " + ", ".join(state["acting_on"]))
    lines = [f"ALLOCATOR · {allocation['headline']} · {mode}"]
    if allocation["next_change"]:
        event = allocation["next_change"]
        at = datetime.fromtimestamp(event["at"]).astimezone().strftime("%Y-%m-%d %H:%M %Z")
        lines.append(f"Next change: {at} · {event['what']} · {event['why']}")
    for row in allocation["programs"]:
        seats = "as written" if row["care"] == "strict" else "; ".join(
                          f"{ladder}: " + ", ".join(s["agent"] + (f" ×{s['lines']}" if "lines" in s else "")
                                                  for s in (chosen if isinstance(chosen, list) else [chosen]))
                          for ladder, chosen in sorted(row["seats"].items())) or "as written"
        lines += [f"{row['words']} · {row['class']} · {row['care']} · {row['state']} · lines {row['lines']} · {seats}",
                  f"  why: {row['why']}"]
    for action in allocation["actions"]:
        lines.append(("Would send: " if not action.get("attempted") else "Sent once: ") + action["text"]
                     if action["kind"] == "steer" else
                     ("Would start: " if not action.get("real_attempt") else "Start attempted once: ") +
                     " ".join(action["arguments"]))
    lines += ["Needs you: " + item for item in allocation["needs_you"]]
    lines += ["Note: " + str(item) for item in allocation["notes"]]
    return "\n".join(lines) + "\n"


def _decide_once(problem, last, *, fresh_logins, time_limit, timings=None, pass_name="unheld"):
    """Use the same budget and copy solve diagnostics outside every answer byte."""
    started = time.perf_counter()
    try:
        module = importlib.import_module("oc_allocator_plan")
    except ModuleNotFoundError as exc:
        if exc.name != "oc_allocator_plan":
            raise
        answer = {"status": "no_solver"}
    else:
        answer = module.solve(problem, time_limit=time_limit)
    if timings is not None:
        timings.setdefault(pass_name, []).append({
            "wall_seconds": time.perf_counter() - started,
            "solver_wall_seconds": copy.deepcopy(getattr(answer, "timings", {}))})
    if answer.get("schema") == "seat-allocation/2":
        for row in answer["programs"]:
            p = next((p for p in problem["programs"] if p["key"] == row["key"]), None)
            funding = answer.get("solver", {}).get("forced_activity_yields", {}).get(row["key"], {})
            if (p is not None and row["state"] == "waiting" and not row.get("lines") and
                    any(item["to"] == 0 for item in funding.values())):
                if p["state"] in {"running", "paused"}:
                    row["state"] = "paused"
                continue
            if (p is not None and row["state"] == "waiting" and not row.get("lines") and
                    p.get("rule", {}).get("closed_routes") and p["state"] in {"running", "paused"}):
                wait = allocation_wait(p, problem["windows"], problem["now"])
                solved_until = (row.get("wait") or {}).get("until")
                if number(solved_until):
                    wait["until"] = solved_until
                row.update(state="paused", seats={}, role_seats={}, wait=wait,
                           why=p["rule"]["why"] + "; no permitted seat fits the plan for new work; waits by rank; " +
                               wait_words(wait))
                answer["waiting"] = [{"key": r["key"], **r["wait"]} for r in answer["programs"] if r.get("wait")]
        if fresh_logins is not None:
            fresh_logins.update({r["key"]: {pool: label for pool, label in (r.get("logins") or {}).items()
                                           if pool in {"claude", "chatgpt"}}
                                  for r in answer["programs"] if not r.get("preview_only") and r.get("lines", 0) > 0 and
                                 r["state"] in {"running", "starting"}})
        return answer
    allocation = greedy_fill(problem, fresh_logins=fresh_logins)
    old = {r["key"]: r for r in (last or {}).get("programs", [])}
    covered = False
    for index, row in enumerate(allocation["programs"]):
        p = next(p for p in problem["programs"] if p["key"] == row["key"])
        if (row["key"] in old and old[row["key"]].get("state") in {"running", "starting"} and
                row["state"] in {"running", "starting"} and row.get("lines", 0) > 0 and
                bool(old[row["key"]].get("seats") or old[row["key"]].get("role_seats")) and
                (old[row["key"]].get("logins", {}).get("chatgpt") in
                 (None, row.get("logins", {}).get("chatgpt"))) and
                not p["rule"].get("pause") and p["state"] != "queued" and not row.get("extras_restored") and
                not forced_accounts(p, problem["windows"]) and
                not forced_accounts({**p, "current": old[row["key"]]}, problem["windows"], now=problem["now"]) and
                not capped_assignments(p, p["current"], problem["windows"]) and
                not forbidden_assignments(p, old[row["key"]]) and not forbidden_assignments(p, p["current"])):
            # Rules still change lines; solver absence does not replace seats.
            previous = old[row["key"]]
            row["seats"] = copy.deepcopy(previous["seats"])
            row["role_seats"] = copy.deepcopy(previous.get("role_seats") or {})
            row["logins"] = copy.deepcopy(previous.get("logins") or {})
            row["audit_level"] = previous["audit_level"]
            covered = True
    if covered:
        allocation["decider"] = "last"
    allocation["solver"] = {"status": answer.get("status", "no_solver"), "fallback": True}
    allocation["notes"].append(f"solver: {answer.get('status', 'no_solver')}; the last allocation and greedy fill carry on")
    return allocation


def _login_stand_losses(problem, held, unheld):
    """Compare period-zero line caps, never full-line hours or seat value."""
    held_rows = {r["key"]: r for r in held["programs"]}
    programs = {p["key"]: p for p in problem["programs"]}
    losses = []
    for row in unheld["programs"]:
        p = programs.get(row["key"])
        if p is None or p.get("preview_only") or row.get("preview_only"):
            continue
        other = held_rows.get(row["key"], {})
        offered = row.get("lines", 0) if row["state"] in {"running", "starting"} else 0
        kept = other.get("lines", 0) if other.get("state") in {"running", "starting"} else 0
        waits = bool(other.get("wait")) and not row.get("wait") and offered > 0
        if kept < offered or waits:
            losses.append({"key": row["key"], "words": p["words"], "held_lines": kept,
                           "unheld_lines": offered, "lines_lost": max(0, offered - kept),
                           "waits": bool(waits or kept == 0)})
    return losses


def _fleet_plan_room(problem, allocation, account):
    """Reprice actual period-zero GPT work and real previews on one login."""
    fleet, room = ChatGPTFleet(problem), FillRoom(problem, chatgpt_account=account)
    forecasts = allocation.get("solver", {}).get("forecasts", {})
    end = problem["periods"][0]["end"]
    for row in allocation["programs"]:
        p = next((p for p in problem["programs"] if p["key"] == row["key"]), None)
        if p is None or row.get("preview_only") or row.get("lines", 0) <= 0:
            continue
        projected = fleet.project(p, row, account)
        proposed = {}
        first = next(iter(forecasts.get(row["key"], [])), None)
        if first is None:
            proposed = cost_profile(p, projected, fleet.windows, (end - problem["now"]) / 3600)
        else:
            for name, cells in first.get("seat_hours", {}).items():
                ladder = p.get("role_overrides", {}).get(name.removeprefix("role:"), {}).get(
                    "ladder", name) if name.startswith("role:") else name
                for (key, source), hours in cells.items():
                    if not source.startswith("chatgpt:") or hours <= 0:
                        continue
                    for w in fleet.windows:
                        if w["account"] != account or not window_scope_matches(w, key):
                            continue
                        cell = (p.get("prices") or {}).get((key, ladder), {}).get(w["id"], {})
                        if number(cell.get("mean")):
                            mean, high = cell["mean"], cell.get("p90")
                            proposed.setdefault(w["id"], []).append((mean * hours,
                                (high if number(high) else mean) * hours))
        for w in fleet.windows:
            if w["account"] != account:
                continue
            pair = p["key"], w["id"]
            old, new = room.own.get(pair, []), proposed.get(w["id"], [])
            # These are replacement calls, not a second copy of standing work.
            if combined_p90(new, .5) > combined_p90(old, .5):
                room.own[pair] = new
    for w in fleet.windows:
        room.used[w["id"]] = sum(mu for (_key, wid), parts in room.own.items() if wid == w["id"]
                                 for mu, _ in parts)
    return room


# @beacon[
#   id=oc-allocator-loop@_fleet_decision,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Keeps the actual unheld GPT fleet decision and shared deadline unchanged while collecting any fleet re-solve wall timings outside canonical inputs and answers.,
# ]
def _fleet_decision(problem, allocation, fresh, last, deadline, *, timings=None):
    """Select ChatGPT from actual work and separately measure any fleet pass."""
    fleet = ChatGPTFleet(problem)
    selected = problem.get("chatgpt_fleet", {}).get("selected")
    if not fleet.enabled or not selected:
        return allocation, fresh
    work, choices = planned_login_work(problem, allocation, fresh)
    chosen = choices.get("chatgpt")
    if chosen is None:
        # A real preview still follows the observed fleet; it is not fresh advice.
        problem["chatgpt_fleet"]["account"] = selected
        return allocation, fresh
    readings = {account: pool_login_room(problem, _fleet_plan_room(problem, allocation, account), account)
                for account in fleet.accounts}
    permitted = []
    for account in fleet.accounts:
        if not readings[account]["available"]:
            continue
        if any(account not in program_accounts(p, problem["windows"]) for p in problem["programs"]
               if fresh.get(p["key"], {}).get("chatgpt")):
            continue
        permitted.append(account)
    target = selected if selected in permitted else min(
        permitted, key=lambda account: (readings[account]["expiry"], account), default=None)
    problem["chatgpt_fleet"].update(account=target, readings=readings)
    components = fleet.components(problem["periods"][0]["end"])
    allocation["chatgpt_fleet"] = {
        "selected": selected, "account": target, "readings": copy.deepcopy(readings),
        "period_end": problem["periods"][0]["end"],
        "paced_room": sum(fleet.room_at(c, problem["periods"][0]["end"]) for c in components),
        "components": components}
    stand = problem.setdefault("login_stability", {}).setdefault("chatgpt", {})
    if target == selected:
        why = (f"ChatGPT stays on {selected.split(':', 1)[1]}: it has room to its 95% line before "
               f"its reset at {login_reset(readings[selected]['reset'])}, and a switch moves every running GPT session")
    elif target:
        why = (f"ChatGPT moves from {selected.split(':', 1)[1]} to {target.split(':', 1)[1]}: "
               f"{readings[selected]['reason']}; {target.split(':', 1)[1]} has the earliest reset with room "
               "for the fleet, and a switch moves every running GPT session")
    else:
        why = ("ChatGPT has no permitted account with room to its 95% line for the coming period's fleet work; "
               "new work uses other admitted seats")
    stand.update(held=target == selected, forced=target != selected, why=why)
    different = target != (f"chatgpt:{chosen}" if chosen else None)
    if different:
        for p in problem["programs"]:
            p["rule"]["hard"] = sorted(set(p["rule"].get("hard", [])) |
                {account for account in fleet.accounts if account != target})
        fresh = {}
        allocation = _decide_once(problem, last, fresh_logins=fresh,
                                 time_limit=max(0, deadline - time.perf_counter()),
                                 timings=timings, pass_name="fleet")
        allocation["chatgpt_fleet"] = {
            "selected": selected, "account": target, "readings": copy.deepcopy(readings),
            "period_end": problem["periods"][0]["end"],
            "paced_room": sum(fleet.room_at(c, problem["periods"][0]["end"]) for c in components),
            "components": components}
    for row in allocation["programs"]:
        row["why"] = "; ".join(filter(None, [row.get("why"), why]))
    allocation.setdefault("notes", []).append(why)
    return allocation, fresh


# @beacon[
#   id=oc-allocator-loop@decide,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Preserves the fleet and Claude stand comparison under one deadline and reports unheld held and fleet solve wall timings only through the caller diagnostic sink; the stand comparison reads each forecast seat-hours key as the typed (seat, account) pair.,
# ]
def decide(problem, last, *, fresh_logins=None, timings=None):
    """Resolve the Claude stand through the actual solver/fill, under one budget.

    Every forecast seat-hours key is the typed ``(seat, account)`` pair.

    Solve unheld first. Only a fresh different Claude route inside the stand
    needs a held pass. Its route restrictions apply before that pass, so the
    returned allocation is always the one priced by its own decider. Both
    passes use the same horizon and share the configured solve deadline.
    A native failure uses the existing fill and history rules, not another
    full-line probe. ChatGPT uses the actual unheld work's physical room to
    its 95% line, never an account-paced share or a six-hour stand.
    Native account cells, not just a row's summary login, determine whether
    the held input would remove any chosen work. Optional timings never enter
    the problem or returned allocation.
    """
    deadline = time.perf_counter() + problem["language"]["defaults"]["solve_seconds"]
    unheld_fresh = {}
    unheld = _decide_once(problem, last, fresh_logins=unheld_fresh,
                          time_limit=max(0, deadline - time.perf_counter()), timings=timings, pass_name="unheld")
    unheld, unheld_fresh = _fleet_decision(problem, unheld, unheld_fresh, last, deadline, timings=timings)
    stand = problem.get("login_stability", {}).get("claude", {})
    accounts = stand.get("comparison_accounts")
    if accounts is None:
        if fresh_logins is not None:
            fresh_logins.update(unheld_fresh)
        return unheld

    held_problem = copy.deepcopy(problem)
    for p in held_problem["programs"]:
        p["rule"]["hard"] = sorted(set(p["rule"].get("hard", [])) | set(accounts))
    work, _choices = planned_login_work(problem, unheld, unheld_fresh)
    different = any(label != stand["selected"] for label in work["claude"])
    if not different:
        forecasts = unheld.get("solver", {}).get("forecasts", {})
        different = any(
            hours > 0 and route_account in accounts
            for row in unheld["programs"] if unheld_fresh.get(row["key"], {}).get("claude") and
            not row.get("preview_only") and row["state"] in {"running", "starting"} and row.get("lines", 0) > 0
            for first in forecasts.get(row["key"], [])[:1]
            for cells in first.get("seat_hours", {}).values()
            for (_route_seat, route_account), hours in cells.items())
    held_fresh = {}
    if different:
        held = _decide_once(held_problem, last, fresh_logins=held_fresh,
                            time_limit=max(0, deadline - time.perf_counter()), timings=timings, pass_name="held")
        losses = _login_stand_losses(problem, held, unheld)
    else:
        # No chosen route is removed by the hold: the same placement is valid,
        # so no second solve is needed just to rediscover it.
        held, held_fresh, losses = unheld, unheld_fresh, []
    comparison = {
        "held_decider": held["decider"], "unheld_decider": unheld["decider"],
        "held_evaluated": different, "period_end": problem["periods"][0]["end"],
        "horizon_hours": problem["horizon_hours"], "losses": losses}
    if losses:
        account = f"claude:{stand['selected']}"
        consequences = []
        for loss in losses:
            lines = f"{loss['held_lines']:g} instead of {loss['unheld_lines']:g} lines"
            consequence = ("wait" if loss["waits"] else
                           f"lose {loss['lines_lost']:g} " + ("line" if loss["lines_lost"] == 1 else "lines"))
            consequences.append(f"{loss['words']} would {consequence} ({lines})")
        why = f"Holding {account}: " + "; ".join(consequences) + "; the login stand yields"
        if stand.get("limit_why"):
            why += "; " + stand["limit_why"]
        stand.update(held=False, forced=True, why=why, comparison=comparison)
        answer, chosen_fresh = unheld, unheld_fresh
    else:
        held_stand = held_problem["login_stability"]["claude"]
        held_stand.update(held=True, forced=False, comparison=comparison)
        if different:
            held_stand["why"] += "; holding costs no program a wait or a line"
        problem.clear()
        problem.update(held_problem)
        stand = problem["login_stability"]["claude"]
        answer, chosen_fresh = held, held_fresh
    # Explain the accepted input, not a post-solve substitution of accounts.
    for p in problem["programs"]:
        if f"claude:{stand['selected']}" in program_accounts(p, problem["windows"]):
            p["rule"]["why"] = "; ".join(filter(None, [p["rule"].get("why"), stand["why"]]))
    for row in answer["programs"]:
        if not row.get("preview_only"):
            row["why"] = "; ".join(filter(None, [row.get("why"), stand["why"]]))
    if fresh_logins is not None:
        fresh_logins.update(chosen_fresh)
    return answer


def observed_seat(row):
    model = row.get("model")
    if isinstance(model, dict):
        name = model.get("id")
        level = model.get("variant") or "default"
    elif isinstance(model, str):
        name, _, level = model.partition("#")
        name, level = name.rsplit("/", 1)[-1], level or "default"
    else:
        return None
    if not name or not row.get("agent"):
        return None
    return {"agent": row["agent"], "seat": f"{name}@{level}"}


def _answer_error(answer, what):
    """One sentence for a refused or unreadable Room answer; never an empty answer read as zero work."""
    error = answer.get("error") or {}
    message = error.get("message") if isinstance(error, dict) else None
    detail = message or "; ".join(str(reason) for reason in (answer.get("stale") or ())) or (
        error.get("code") if isinstance(error, dict) else None) or "coverage is not ok"
    return ValueError(f"the engine cannot read {what}: {detail}")


# @beacon[
#   id=oc-allocator-loop@room_programs,
#   slice_labels=opc-allocator,opc-room-api,
#   kind=ast,
#   comment=Page every indexed program's Program Core reading once for a look: canonical status, Dan's pause, live turn and active sessions. An absent index refuses the look instead of reading as no programs.,
# ]
def room_programs(room, *, limit=200):
    """Every indexed program's core reading, paged: {handle: {status, paused, unknown, ...}}."""
    rows, cursor, page = {}, None, {}
    while True:
        page = room.programs(limit=limit, cursor=cursor)
        if not page.get("ok") or page.get("error") or not isinstance(page.get("items"), list):
            raise _answer_error(page, "its programs")
        for row in page["items"]:
            if not isinstance(row, dict) or not row.get("program"):
                continue
            rows[row["program"]] = {
                "status": row.get("status"), "paused": bool(row.get("paused")),
                "unknown": str(row.get("status") or "").upper() == "UNKNOWN",
                "turn_live": row.get("turn_live"), "quiet_since": row.get("quiet_since"),
                "active_sessions": list(row.get("active_sessions") or ())}
        if not page.get("has_more"):
            return rows, page
        cursor = page.get("next_cursor")


# @beacon[
#   id=oc-allocator-loop@room_sessions,
#   slice_labels=opc-allocator,opc-room-api,
#   kind=ast,
#   comment=Page every live indexed session for a look, admitting starting and recovering phases by Room's own rule. Refuses an unreadable answer; a silent backend becomes an explicit note instead of an empty list.,
# ]
def room_sessions(room, *, limit=200):
    """Every live session row Room admits (starting, running, waiting, recovering), paged."""
    rows, cursor, page = [], None, {}
    while True:
        page = room.sessions(running=True, limit=limit, cursor=cursor)
        if not page.get("ok") or page.get("error") or not isinstance(page.get("items"), list):
            raise _answer_error(page, "its live sessions")
        rows.extend(row for row in page["items"] if isinstance(row, dict) and row.get("id"))
        if not page.get("has_more"):
            return rows, page
        cursor = page.get("next_cursor")


def coverage_state(entry):
    """One answer's per-source coverage state: Room's answers carry the typed state itself."""
    if isinstance(entry, str):
        return entry
    return entry.get("state") if isinstance(entry, dict) else None


def coverage_notes(coverage, stale=()):
    """Name every backend whose live-session listing that look could not trust (not_offered is normal)."""
    notes, flagged = [], set()
    for backend in ("claude", "opencode", "antigravity"):
        state = coverage_state((coverage or {}).get(backend))
        if state in ("silent", "stale", "unknown", "not_indexed") or (
                state == "not_offered" and backend != "antigravity"):
            notes.append(f"{backend} live sessions are {state or 'unknown'}")
            flagged.add(backend)
    for reason in stale or ():
        if str(reason).split(":", 1)[0].strip().lower() in flagged:
            notes.append(str(reason))
    return notes


# @beacon[
#   id=oc-allocator-loop@room_execution,
#   slice_labels=opc-allocator,opc-room-api,
#   kind=ast,
#   comment=Build one look's observed execution from Room programs and live sessions, joining the running envelope's seat attribution when it is readable. Room is the only liveness verdict; pools, agents and models never decide what is running.,
# ]
def room_execution(*, room=None, attribution=None):
    """The look's observed execution envelope: Room's verdict plus readable seat attribution.

    ``attribution`` is the shared running envelope (sid, pool, agent, model, seat_role, owner), or None
    when it could not be read: the look then proceeds on Room's rows and says what it lacks. An
    unreadable engine, or an index the keeper's Meta step has never built, raises: no observation is
    never the same answer as nothing running.
    """
    owned = room is None
    if owned:
        from engine.room import Room
        try:
            room = Room.open()
        except Exception as error:  # an unopened engine is unknown observation, never an empty fleet
            raise ValueError(f"the engine cannot answer for observed execution: {error}") from error
    try:
        programs, program_page = room_programs(room)
        program_coverage = program_page.get("coverage") or {}
        if coverage_state(program_coverage.get("index")) == "absent":
            raise ValueError("the engine's index is absent: the keeper's Meta step has not run, so no session's "
                             "lifecycle can be read and this look refuses to act on an unknown fleet")
        live, session_page = room_sessions(room)
        as_of = session_page.get("as_of") or program_page.get("as_of")
    finally:
        if owned:
            room.store.close()
    coverage = {**program_coverage, **(session_page.get("coverage") or {})}
    notes = coverage_notes(coverage, session_page.get("stale") or ())
    known, status = {}, "ok"
    if isinstance(attribution, dict):
        for row in attribution.get("sessions") or []:
            if isinstance(row, dict) and row.get("sid"):
                known[row["sid"]] = row
        for note in attribution.get("notes") or []:
            if note not in notes:
                notes.append(note)
        if attribution.get("status") == "partial" or notes:
            status = "partial"
    else:
        notes.append("the running envelope's seat attribution is unreadable: pools, agents and models are unknown "
                     "for this look, so its lines and in-flight commitments are partly unmeasured")
        status = "partial"
    sessions = []
    for item in live:
        seat = known.get(item["id"]) or {}
        row = {"sid": item["id"], "backend": item.get("backend"), "program": item.get("program"),
               "socket": item.get("socket"), "parent": item.get("parent"), "title": item.get("title"),
               "state": item.get("state"), "phase": item.get("phase"), "kind": item.get("kind"),
               "owner_kind": seat.get("owner_kind"), "manager": bool(seat.get("manager")),
               "role": seat.get("role") or item.get("role") or "unknown",
               "seat_role": seat.get("seat_role") or item.get("role"),
               "agent": seat.get("agent"), "model": seat.get("model"), "pool": seat.get("pool")}
        if item.get("accounting_owner"):
            row["accounting_owner"] = item["accounting_owner"]
        sessions.append(row)
    return {"schemaVersion": 1, "mode": "running",
            "asOf": int(float(as_of) * 1000) if number(as_of) else 0, "status": status,
            "notes": notes, "error": None, "sessions": sessions, "core_programs": programs,
            "source": "room"}


# @beacon[
#   id=oc-allocator-loop@observe,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads actual execution only from this look's observed sessions and keeps an unobserved launch as planned_running, never as running; honors Program Core's pause and refuses to fill a program whose core state is unknown. Repairs impossible running zeros and releases lifted holds without bypassing Start.,
# ]
def observe(programs, running, state, counts=None):
    """Separate observed execution from a saved plan, repair running zeros and release lifted holds.

    ``running`` is this look's one observation (Room's live sessions with their seat attribution). A
    program with no live session reads planned_running once a launch was attempted for it, so a stale
    saved state never claims work that is not running; a program Dan paused in Program Core reads
    paused, and one whose core state cannot be read is never started. Only an impossible running zero
    (running, no line, sessions observed) is repaired; a saved line is otherwise the serving cap.
    """
    rows = running.get("sessions", [])
    core = running.get("core_programs") or {}
    counts = counts or {}
    for p in programs["programs"]:
        saved = state["programs"].setdefault(p["key"], {})
        roots = {p["key"], p.get("program"), saved.get("started_root")}
        mine = [r for r in rows if r.get("program") and r.get("program") in roots]
        info = next((core[handle] for handle in (p.get("program"), saved.get("started_root"), p["key"])
                     if handle and handle in core), {})
        if info.get("paused"):
            saved["core_paused"] = True
        else:
            saved.pop("core_paused", None)
        if info.get("unknown") and not info.get("paused"):
            saved["core_unknown"] = True
        else:
            saved.pop("core_unknown", None)
        if counts.get(p["key"], {}).get("lines") is not None:
            observed = counts[p["key"]]["lines"]
        else:
            roles = {str(r).replace("-", " ").replace("_", " ").casefold()
                     for r in p["ladders"].get("implementers", {}).get("roles", [])}
            observed = sum(str(r.get("seat_role") or r.get("role") or "").replace("-", " ").replace(
                "_", " ").casefold() in roles for r in mine)
        saved["observed_lines"] = observed
        if mine:
            accounts = {r.get("pool") for r in mine if r.get("pool")}
            if accounts:
                saved["running_accounts"] = sorted(accounts)
                for account in accounts:
                    if ":" in account:
                        pool, login = account.split(":", 1)
                        saved.setdefault("logins", {})[pool] = login
        previous = saved.get("state")
        if previous == "held" and not p.get("hold"):
            previous = None
        if previous in {"halted", "paused", "held"}:
            execution = previous
        elif mine:
            execution = "running"
        elif previous in {"running", "planned_running"} or saved.get("start_attempted") or saved.get("started_root"):
            # A launch was attempted; nothing is observed now. It is a plan, never a running program.
            execution = "planned_running"
        else:
            execution = "queued"
        if p.get("hold") and not mine:
            execution = "held"
        saved["state"] = execution
        if "lines" not in saved or (saved.get("state") == "running" and
                                   saved["lines"] == 0 and observed > 0):
            saved["lines"] = observed
        saved.setdefault("seats", {})
        saved.setdefault("role_seats", {})
        if not saved["seats"]:
            norm = lambda value: str(value).replace("-", " ").replace("_", " ").casefold()
            for ladder, block in p["ladders"].items():
                candidates = [r for r in mine if norm(r.get("seat_role") or r.get("role")) in
                              {norm(role) for role in block.get("roles", [])}]
                chosen = [seat for r in sorted(candidates, key=lambda r: r["sid"])
                          if (seat := observed_seat(r))]
                if not chosen:
                    continue
                if ladder == "implementers":
                    groups = {}
                    for seat in chosen:
                        key = seat["seat"], seat["agent"]
                        groups.setdefault(key, {**seat, "lines": 0})["lines"] += 1
                    saved["seats"][ladder] = list(groups.values())
                else:
                    saved["seats"][ladder] = chosen[0]
            for role, block in p.get("role_overrides", {}).items():
                chosen = [seat for r in mine if norm(r.get("seat_role") or r.get("role")) == norm(role)
                          and (seat := observed_seat(r))]
                if chosen:
                    saved["role_seats"][role] = [{**seat, **({"lines": 1} if block["ladder"] == "implementers" else {})}
                                                 for seat in chosen]
        saved.setdefault("audit_level", p.get("audit_level_fixed"))
        saved.setdefault("since", running.get("asOf", 0) / 1000)


# @beacon[
#   id=oc-allocator-loop@latest_record,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Look up the newest committed look_snapshot row via Room.allocator_artifacts (swallowing Room/query exceptions into {}) and read that JSON file from disk under <state_dir>/looks/ via read_json; returns {} when absent or unreadable.,
# ]
def latest_record(directory, state, *, store=None):
    """The newest registered look record; → {} when no look has ever committed."""
    from engine.room import Room
    own = store is None
    if own:
        try:
            room = Room.open()
        except Exception:  # noqa: BLE001 — a first look has no record
            return {}
    else:
        room = Room.over(store)
    try:
        rows = ((room.allocator_artifacts(look_id=state.get("last_look_id"), artifact_kind="look_snapshot",
                                         limit=1).get("data") or {}).get("items") or [])
        if not rows:
            rows = ((room.allocator_artifacts(artifact_kind="look_snapshot", limit=1).get("data") or {})
                    .get("items") or [])
    except Exception:  # noqa: BLE001 — an unreadable artifact set is no record
        return {}
    finally:
        if own:
            room.store.close()
    if not rows:
        return {}
    return read_json(Path(rows[0]["path"]), {})


# @beacon[
#   id=oc-allocator-loop@unseen_priced_cells,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Selects each priced ledger call once using a pruned allocator-owned id set; fresh states skip pre-existing spend and old states migrate without charging the overlap twice.,
# ]
def unseen_priced_cells(cells, state, now):
    """De-duplicate B's call ids, not its call clock or its pricing formula.

    A new state never charges calls older than its first look. An old state
    without ids baselines the pre-last-look overlap once, as ruled in
    [ap:8P8BSV]. Unpriced calls stay eligible until B can price them.
    """
    migrating = "spend_cursor" not in state
    boundary = state.get("last_look_at", now)
    cursor = state.setdefault("spend_cursor", {
        "started_at": now if "last_look_at" not in state else None, "seen": {}})
    seen, selected = cursor["seen"], []
    for cell in cells:
        ident, at = cell["id"], cell["timestamp"]
        if ident in seen:
            continue
        before_state = cursor["started_at"] is not None and at < cursor["started_at"]
        if before_state or (migrating and at < boundary):
            seen[ident] = at
        elif number(cell.get("cost")):
            selected.append(cell)
            seen[ident] = at
    # Prune after selection: a long gap still needs the previous look's ids
    # while reading its entire interval plus overlap.
    cursor["seen"] = {ident: at for ident, at in seen.items()
                      if at >= now - SPEND_OVERLAP_SECONDS}
    return selected


@contextmanager
def open_allocator(allocator=None):
    """Yield the Allocator writer: the one given, or the live engine store's, opened for this call only."""
    if allocator is not None:
        yield allocator
        return
    from engine.alloc import Allocator
    with Allocator.open() as writer:
        yield writer


# @beacon[
#   id=oc-allocator-loop@look_snapshot,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Capture in one read snapshot before decide the global ladders/budget revisions and per-program queue, hold, policy and directive versions plus Conductor caller identity; swallows calling_session() exceptions and falls back to ambient OPENCODE_SESSION_ID.,
# ]
def _look_snapshot(write, programs):
    """One pre-decide read of every generation witness; a missing table means the witness is simply absent."""
    from engine.meta import calling_session
    store = write.store
    snapshot = {"ladders_revision": 0, "budget_revision": 0, "programs": {}}
    try:
        caller = calling_session()
    except Exception:  # noqa: BLE001 — no session identity is no Conductor claim
        caller = os.environ.get("OPENCODE_SESSION_ID") or None
    with store.read_snapshot():
        look = store.read("SELECT ladders_revision, budget_revision FROM alloc_look_state WHERE scope='*'")
        if look:
            snapshot["ladders_revision"] = int(look[0]["ladders_revision"] or 0)
            snapshot["budget_revision"] = int(look[0]["budget_revision"] or 0)
        governs = bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_programs'"))
        tenured = bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_tenures'"))
        for p in programs.get("programs", []):
            key, root = p["key"], p.get("program")
            entry = {"queue_version": 0, "hold_id": None, "hold_version": None,
                     "policy_version": 0, "directive_id": None, "caller": None}
            queue_row = store.read("SELECT queue_key, version FROM alloc_queue "
                                   "WHERE queue_key=? OR program=?", (key, root or key))
            if queue_row:
                entry["queue_version"] = int(queue_row[0]["version"] or 0)
                active = store.read("SELECT hold_id, version FROM alloc_holds "
                                    "WHERE queue_key=? AND state='active'", (queue_row[0]["queue_key"],))
                if active:
                    entry["hold_id"] = active[0]["hold_id"]
                    entry["hold_version"] = int(active[0]["version"] or 0)
            if root:
                policy = store.read("SELECT version FROM alloc_program_policy WHERE program=?", (root,))
                entry["policy_version"] = int(policy[0]["version"] or 0) if policy else 0
                effective = store.read("SELECT directive_id FROM alloc_directives "
                                       "WHERE program=? AND disposition='effective'", (root,))
                entry["directive_id"] = effective[0]["directive_id"] if effective else None
                if caller and governs:
                    program_row = store.read("SELECT conductor FROM meta_programs "
                                             "WHERE handle=? OR core=?", (root, root))
                    named = program_row and program_row[0]["conductor"] == caller
                    holds = tenured and bool(store.read(
                        "SELECT 1 FROM meta_tenures WHERE program=? AND session=? LIMIT 1", (root, caller)))
                    if named or holds:
                        entry["caller"] = caller
            snapshot["programs"][key] = entry
    return snapshot


def _witness(snapshot, p, field, default=None):
    """One generation witness from the pre-decide snapshot; an absent value is the caller's default."""
    entry = ((snapshot or {}).get("programs") or {}).get(p.get("key")) or {}
    value = entry.get(field)
    return default if value is None else value


def _directive_from_change(change, look_id):
    """One §6.8 change as a typed directive and its ordered seat rungs, ready for the atomic commit."""
    from engine.alloc.models import DirectiveRecord, DirectiveSeat
    seats, rank = [], 0
    for roles, rows in (change.get("seats") or {}).items():
        for row in (rows if isinstance(rows, list) else [rows]):
            if not isinstance(row, dict) or not row.get("agent"):
                continue
            seats.append(DirectiveSeat(role_or_ladder=str(roles), rank_order=rank,
                                       agent=str(row["agent"]), slot_count=int(row.get("lines") or 1)))
            rank += 1
    if change.get("conductor"):
        seats.append(DirectiveSeat(role_or_ladder="conductor", rank_order=rank,
                                   agent=str(change["conductor"]), slot_count=1))
    directive = DirectiveRecord(
        verb=str(change["verb"]), program=str(change.get("program") or ""), look_id=look_id,
        why=str(change.get("why") or ""), has_lines=1 if "lines" in change else 0,
        lines=change.get("lines"), lines_held_by_dan=1 if change.get("held_by_dan") else 0,
        has_audit_level=1 if change.get("audit_level") else 0, audit_level=change.get("audit_level"),
        has_seats=1 if seats else 0, has_wait=1 if change.get("until") else 0,
        wait_reason=str(change.get("until") or ""))
    return directive, tuple(seats)


# @beacon[
#   id=oc-allocator-loop@witnessed_effect,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Run one live external start or login switch in three witnessed phases: the write-ahead intent with the whole pre-decide generation as its witnesses, the real child in its own session through Popen(start_new_session=True) with proc_witness and attach_external_child committed BEFORE communicate, and then the honest outcome through finish_external_actuation; a spawn OSError leaves the child unwitnessed and a timeout, missing exit or uncertain outcome is recorded as submission_state='uncertain' that is reported, never retried, and the redacted outcome, why and loop_mode land in detail.,
# ]
def _witnessed_effect(write, *, kind, subject, program, look_id, slot, arguments, snapshot, now,
                      pool="", selected_account="", target_account="", decision_kind="",
                      decision_sequence=0, edge_anchor=None, actuation_id=None,
                      why="", loop_mode="acting"):
    """Three-phase witnessed external effect; → the action-shaped result, never a guess."""
    from proc_witness import proc_witness
    from allocator_actuation import COMMAND_TIMEOUT
    act_row = write.begin_external_actuation(
        kind=kind, subject=subject, program=program, look_id=look_id, slot=slot,
        actuation_id=actuation_id or f"{kind}:{look_id}:{slot}", mode="live", pool=pool,
        selected_account=selected_account, target_account=target_account, decision_kind=decision_kind,
        decision_sequence=int(decision_sequence), edge_anchor=edge_anchor,
        expected_queue_version=_witness(snapshot, {"key": subject}, "queue_version", 0),
        expected_hold_id=_witness(snapshot, {"key": subject}, "hold_id"),
        expected_ladders_revision=(snapshot or {}).get("ladders_revision", 0),
        expected_budget_revision=(snapshot or {}).get("budget_revision", 0), now=now)
    try:
        child = subprocess.Popen(["bash", str(LAUNCHER), *arguments], start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
    except OSError as exc:
        result = {"exit_code": None, "stdout": "", "stderr": "", "error": str(exc), "timed_out": False}
    else:
        # A witness must describe an effect that has begun. The child is exec'd but still loading its own
        # image when Popen returns, so give it one bounded settle before its identity is recorded; a child
        # that dies in that window is then witnessed as dead rather than assumed started.
        settle = time.monotonic() + SPAWN_SETTLE_SECONDS
        while child.poll() is None and time.monotonic() < settle:
            time.sleep(SPAWN_SETTLE_MILLISECONDS / 1000.0)
        witness = proc_witness(child.pid) or {}
        write.attach_external_child(act_row["actuation_id"], child_pid=child.pid,
                                    child_pgid=os.getpgid(child.pid),
                                    child_start_ticks=witness.get("start_ticks"),
                                    child_boot_id=witness.get("boot_id") or "", now=now)
        try:
            stdout, stderr = child.communicate(timeout=COMMAND_TIMEOUT)
        except subprocess.TimeoutExpired:
            child.kill()
            stdout, stderr = child.communicate()
            result = {"exit_code": None, "stdout": stdout or "", "stderr": stderr or "", "timed_out": True,
                      "error": f"the effect timed out after {COMMAND_TIMEOUT} seconds; nothing was retried"}
        except OSError as exc:
            result = {"exit_code": None, "stdout": "", "stderr": "", "error": str(exc), "timed_out": False}
        else:
            result = {"exit_code": child.returncode, "stdout": stdout or "", "stderr": stderr or "",
                      "error": None, "timed_out": False}
    if kind == "start":
        root = started_root({"result": result})
        sub_state = ("sent" if result.get("exit_code") == 0 else
                     "uncertain" if result.get("exit_code") is None or result.get("timed_out") else "failed")
        write.finish_external_actuation(
            act_row["actuation_id"],
            submission_state=sub_state,
            application_state="applied" if root else (
                "pending" if sub_state == "uncertain" else "failed"),
            started_root=root, error_code="" if root else "start_unconfirmed", now=now)
        return {**result, "started_root": root}
    outcome = login_outcome(pool, result, target=target_account)
    applied = outcome["status"] in ("switched", "already selected")
    sub_state = ("uncertain" if (outcome["status"] == "uncertain" or
                                 result.get("exit_code") is None or result.get("timed_out")) else "sent")
    write.finish_external_actuation(
        act_row["actuation_id"],
        submission_state=sub_state,
        application_state="applied" if applied else (
            "pending" if outcome["status"] == "uncertain" else "failed"),
        login_stands={pool: {"selected": target_account, "since": now}} if applied else None,
        error_code="" if applied else f"login_{outcome['status']}",
        detail={"outcome": outcome, "why": why, "loop_mode": loop_mode}, now=now)
    return {**result, "outcome": outcome}


# @beacon[
#   id=oc-allocator-loop@recover_external,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Settle a crashed look's own external actuations BEFORE this look acts: a still-submitted start or login switch becomes uncertain, a crashed start is never respawned and keeps start_attempted with its recorded process group, and a crashed login switch gets exactly ONE covering login_notice actuation; → the needs-you lines the look reports.,
# ]
def _recover_external(write, history, state, now, look_id, next_slot):
    """Recover crashed external intents without resending any of them; → the needs-you lines."""
    needs = []
    for action in history:
        if action.get("kind") not in ("start", "login_switch"):
            continue
        if action.get("receipt", {}).get("delivery_state") not in ("pending", "unknown"):
            continue
        ident = action["id"]
        row = None
        try:
            with write.store.read_snapshot():
                found = write.store.read("SELECT * FROM alloc_actuations WHERE actuation_id=?", (ident,))
            row = dict(found[0]) if found else None
        except Exception:  # noqa: BLE001 — the action list already said what happened
            row = None
        if row and row.get("submission_state") == "submitted":
            try:
                write.mark_actuation_uncertain(ident, error_code="look_interrupted_before_outcome", now=now)
            except Exception:  # noqa: BLE001 — a later resolve still owns the row
                pass
        if action["kind"] == "start":
            saved = state["programs"].setdefault(action["key"], {})
            saved["start_attempted"] = True
            needs.append(f"{action.get('words') or action['key']}: an interrupted start is never resent; "
                         "the Manager resolves its recorded process group")
            continue
        if row is not None and row.get("notice_actuation_id"):
            continue
        pool = action.get("pool") or ""
        try:
            write.record_actuation(
                actuation_id="notice:" + ident, look_id=look_id, slot=next_slot(), kind="login_notice",
                subject="login:" + pool, mode="live", submission_state="sent", application_state="pending",
                pool=pool, selected_account=action.get("selected") or "",
                target_account=action.get("target") or "",
                decision_kind=action.get("decision_kind") or "switch",
                decision_sequence=action.get("decision_sequence") or 0,
                covered_actuation_id=ident,
                detail={"why": "an interrupted login switch is never resent; the Manager decides",
                        "decision_action_id": ident}, now=now)
        except Exception:  # noqa: BLE001 — the switch itself is already recorded
            pass
        needs.append(f"{pool or 'login'}: an interrupted switch is never resent; the Manager decides")
    return needs


# @beacon[
#   id=oc-allocator-loop@artifact_record,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Write one look artifact under <state_dir> (atomic JSON + fsync for look_snapshot and problem_input; non-atomic Path.write_text for cockpit.txt despite its docstring) and return its SHA-256 and byte-size registration record for alloc_artifacts.,
# ]
def _artifact_record(look_id, kind, target, payload, *, now, text=False):
    """Write one look file atomically and describe it with its exact SHA-256 and size."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if text:
        target.write_text(str(payload), encoding="utf-8")
    else:
        atomic_json(target, payload)
    data = target.read_bytes()
    return {"artifact_id": f"{kind}:{look_id}", "look_id": look_id, "artifact_kind": kind,
            "path": str(target), "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data), "schema_name": kind, "created_at": now}


def _notice_record(look_id, scope, code, headline, *, severity="info", subject_program=None,
                   subject_pool="", signature=None, margin=None, now=None, detail=None):
    """One typed notice row; a signature-bearing notice keeps its stable id across looks."""
    ident = code + ":" + digest({"scope": scope, "code": code,
                                 "signature": signature if signature is not None else headline,
                                 "subject": subject_program or subject_pool})[:16]
    return {"notice_id": ident, "look_id": look_id, "scope": scope, "code": code, "state": "active",
            "severity": severity, "subject_program": subject_program, "subject_pool": subject_pool,
            "signature_sha256": digest({"signature": signature if signature is not None else headline}),
            "margin_value": margin, "headline": str(headline), "first_seen_at": now, "last_seen_at": now,
            "detail_json": detail or {}}


def _manager_candidates(write):
    """Each open Manager candidate's two-look counter, rebuilt from its own typed notice row."""
    items, seen = {}, None
    try:
        with write.store.read_snapshot():
            rows = write.store.read("SELECT * FROM alloc_notices WHERE scope IN "
                                    "('manager_recommendation','overhead_overrun') AND state='active'")
    except Exception:  # noqa: BLE001 — no typed notices yet means no candidate yet
        return {"schema": "allocator-manager-candidates/1", "look": None, "items": {}}
    for row in rows:
        detail = row["detail_json"]
        detail = json.loads(detail) if isinstance(detail, str) else (detail or {})
        key = detail.get("key")
        if not key:
            continue
        items[key] = {"signature": detail.get("signature"), "count": int(row["observed_count"] or 1),
                      "since": row["first_seen_at"]}
        seen = row["last_seen_at"]
    return {"schema": "allocator-manager-candidates/1", "look": seen, "items": items}


def _notice_records(allocation, recommendations, margins, look_id, now):
    """Every typed notice one look registers: attention, notes, and its live Manager recommendations."""
    notices = []
    for text in allocation.get("needs_you") or []:
        notices.append(_notice_record(look_id, "cockpit_attention", "other", _text_or(text),
                                      severity="action", now=now))
    for text in allocation.get("notes") or []:
        notices.append(_notice_record(look_id, "cockpit_note", "other", _text_or(text), now=now))
    for key, notice in (recommendations or {}).items():
        overhead = notice.get("kind") == "overhead_notice"
        notices.append(_notice_record(
            look_id, "overhead_overrun" if overhead else "manager_recommendation",
            "overhead_overrun" if overhead else "other",
            _text_or(notice.get("text") or key), severity="action",
            subject_program=((key.removeprefix("manager:overhead:").split("]")[0] + "]")
                             if overhead and re.match(r"\[ap:[A-Za-z0-9]{6}\]",
                                                      key.removeprefix("manager:overhead:")) else None),
            subject_pool=notice.get("pool") or "", signature=notice.get("signature"),
            margin=(margins.get(key) or {}).get("new"), now=now,
            detail={"key": key, "signature": notice.get("signature"),
                    "note": _text_or(notice.get("text") or key)}))
    return notices


def _text_or(item):
    """One record or string as display text, without inventing a sentence."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("text") or item.get("what") or item.get("detail") or item)
    return str(item)


# @beacon[
#   id=oc-allocator-loop@record_look,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Persist one look's closure set through the Allocator sole writer: the global hard and watch accounts and each program's own hard accounts, closed routes and watch accounts. Room.allocator reads these rows at every seat start, so a failed write refuses the look instead of leaving a mirror ahead of the store.,
# ]
def record_look(problem, now, *, hard_accounts=(), watch_accounts=(), allocator=None):
    """Write this look's alloc_look_state rows: '*' for programless work, one per program handle."""
    rows = {}
    with open_allocator(allocator) as write:
        try:
            rows["*"] = write.record_look("*", hard_accounts=sorted(hard_accounts),
                                          closed_routes={}, watch_accounts=sorted(watch_accounts), look_at=now)
            for p in problem["programs"]:
                handle = p.get("program")
                if not handle:
                    continue
                rule = p.get("rule") or {}
                rows[handle] = write.record_look(
                    handle, hard_accounts=rule.get("hard") or [], closed_routes=rule.get("closed_routes") or {},
                    watch_accounts=rule.get("watch") or [], look_at=now)
        except ValueError:
            raise
        except Exception as error:  # the store refused or could not be read: no look acts on unwritten closures
            raise ValueError(f"the allocator policy store refused this look's closures: {error}") from error
    return rows


def _policy_fields(write, handle, change):
    """The policy kwargs one delivered change implies; a run clears only the allocator's own pause."""
    fields, seats = {}, {}
    for roles, chosen in (change.get("seats") or {}).items():
        rows = chosen if isinstance(chosen, list) else [chosen]
        agent = next((str(row.get("agent")) for row in rows if isinstance(row, dict) and row.get("agent")), None)
        if agent:
            for role in (part.strip() for part in str(roles).split(",")):
                if role:
                    seats[role] = agent
    if change.get("conductor"):
        seats["conductor"] = str(change["conductor"])
    current = None
    if change.get("verb") != "pause":
        from engine.alloc import read_policy
        current = read_policy(write.store, handle)
    if "lines" in change:
        fields["lines_cap"] = int(change["lines"])
    if seats:
        fields["set_seats"] = seats
    if change.get("verb") == "pause":
        fields["state"] = "paused"
    elif current is None or current.get("state", "active") == "active" or (
            current.get("state") == "paused" and current.get("source") in ("allocator_loop", "allocator_seat")):
        # A run clears only the allocator's own pause; Dan's, a Manager's or a seat's stands.
        fields["state"] = "active"
    return fields


# @beacon[
#   id=oc-allocator-loop@write_policy,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Write one delivered allocation change as alloc_program_policy through the Allocator sole writer, with the composed allocator line kept as a display-only summary. Dan's or a Manager's pause is never cleared by a routine run, and the summary is never parsed back into policy.,
# ]
def write_policy(handle, change, *, now=None, source="allocator_loop", updated_by="allocator_loop", allocator=None):
    """Persist a delivered change's line cap, role seats, pause state and display text; None when it changes none.

    A run clears only a pause the allocator itself set (the row's source says so); a pause by Dan, a
    Manager or a seat stands. ``line_summary`` is display text: nothing reads it back as a decision.
    A queue entry that is not yet a program (its key is a digest of Dan's words) has no policy row.
    """
    from engine.alloc import canonical_program
    try:
        canonical_program(handle)
    except ValueError:
        return None
    with open_allocator(allocator) as write:
        try:
            fields = _policy_fields(write, handle, change)
            summary = change.get("line_summary")
            if not fields and not summary:
                return None
            if summary:
                fields["line_summary"] = str(summary)
            return write.set_policy(handle, source=source, updated_by=updated_by,
                                    now=time.time() if now is None else now, **fields)
        except ValueError:
            raise
        except Exception as error:
            raise ValueError(f"the allocator policy store refused {handle}'s change: {error}") from error


# @beacon[
#   id=oc-allocator-loop@write_policy_and_notify,
#   slice_labels=opc-allocator,opc-mail,opc-engine,
#   kind=ast,
#   comment=Commit one delivered allocator change's policy row and its Mail steer in ONE literal ("alloc", "msg") outbox transaction through Allocator.set_policy_and_notify, reusing write_policy's exact field extraction; StoreError propagates unwrapped so a rollback is observable and neither table keeps a partial write.,
# ]
def write_policy_and_notify(handle, change, *, message_body, message_key, now=None,
                            source="allocator_loop", updated_by="allocator_loop", allocator=None):
    """Persist one delivered change and enqueue its message atomically; → (policy row, message row)."""
    from engine.alloc import canonical_program
    canonical_program(handle)
    with open_allocator(allocator) as write:
        fields = _policy_fields(write, handle, change)
        ident = "directive:" + digest({"kind": "policy", "key": handle, "message_key": message_key})[:24]
        directive, seats = _directive_from_change(change, f"policy:{message_key}")
        policy, _directive, _actuation, message = write.commit_directive_and_notify(
            program=handle, directive=directive, seats=seats, directive_id=ident,
            actuation_id="actuation:" + ident.removeprefix("directive:"),
            look_id=f"policy:{message_key}", slot=0, message_body=str(message_body),
            message_key=message_key, kind="steer", when="now", source=source, updated_by=updated_by,
            now=time.time() if now is None else now, **fields)
        return policy, message


# @beacon[
#   id=oc-allocator-loop@perform_look,
#   slice_labels=opc-allocator,opc-mail,opc-engine,
#   kind=ast,
#   comment=One look of the deterministic allocator loop under LookLock: captures pre-decide generation snapshot (_look_snapshot), settles crashed external actuations, runs observe/build_problem/apply_rules/record_look, reads the prior look_snapshot JSON from disk via latest_record, runs decide/keep_stable/enforce_seat_caps, executes acting login switches and starts via three-phase _witnessed_effect, sends Manager notices and commits acting steers atomically across ("alloc", "msg") with C15 witnesses, writes three files under <state_dir> via _artifact_record (looks/<stamp>[-N].json, looks/<stamp>-problem-input.json, non-atomic cockpit.txt), and commits the final checkpoint atomically via commit_look_checkpoint.,
# ]
def perform_look(windows, programs, prices, running, state, directory, now, *, counts=None, crash=None,
                 allocator=None):
    """Commit spend and structured Extras with actionable starts and local forced changes.

    Login actions precede program launches and never mutate program state.
    Fresh positive-work choices are separate from historical fallback. Steers
    and Manager notices speak as Seat allocator. Definite not-sent steers do
    not apply their intentions; crash is a test-only hook.
    Saved waits retain the decider's binding account when a route was closed.
    Each adapted program records one exposure entry, including zero, with the
    final proposed lines and a live session of any role matched by key, compiled
    root or saved started root, exactly as observe does; the store is the only
    record. Diagnostic timings live only on the look record, never its canonical
    inputs. Delivered audit-only changes start the same stand clock as seat
    changes. Overrun notices share that live identity test and require a current
    seat on the account; historical balances and every rule input stay unchanged.
    This look's closures reach alloc_look_state through the Allocator before any
    action, and each delivered allocation change commits its directive, policy
    and Mail row in one transaction with its own ActuationRecord (line and seat
    change, credit at change, why and loop mode); the checkpoint carries EVERY
    program's dwell and credit ledger, not only the demand-resolved ones; a
    refused write refuses the look, so a mirror is never ahead of the store.
    ``allocator`` is a test seam only.
    """
    from engine.alloc import ActuationRecord, UNSET as _UNSET
    state, programs, prices = {**initial_state(), **copy.deepcopy(state)}, copy.deepcopy(programs), copy.deepcopy(prices)
    timings = {"basis": "Wall seconds; nested and concurrent intervals overlap, with no per-thread CPU claim.",
               "readers": copy.deepcopy(getattr(prices, "timings", {})), "build_problem": {},
               "solves": {"unheld": [], "held": [], "fleet": []}}
    if "build_problem.preview" in timings["readers"]:
        timings["build_problem"]["preview"] = timings["readers"].pop("build_problem.preview")
    prices["running"] = copy.deepcopy(running)
    for p in programs["programs"]:
        if not p.get("program"):
            old_key = p["key"]
            p["key"] = "queue:" + digest({"words": p["words"], "start": p.get("start")})
            for name in ("programs", "spend", "demand"):
                if old_key in prices.get(name, {}):
                    prices[name][p["key"]] = prices[name].pop(old_key)
    # The look's own identity is its unique record file name, so a legitimate re-run at the same clock
    # (a retry after a crash) can never collide with the previous run's registered artifacts.
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H-%M-%S.%fZ")
    looks = Path(directory) / "looks"
    looks.mkdir(parents=True, exist_ok=True)
    relative = Path("looks") / (stamp + ".json")
    path = Path(directory) / relative
    suffix = 0
    while path.exists():
        suffix += 1
        relative = Path("looks") / (stamp + f"-{suffix}.json")
        path = Path(directory) / relative
    look_id = "look:" + relative.stem
    slots = [0]

    def next_slot():
        slot = slots[0]
        slots[0] += 1
        return slot

    with open_allocator(allocator) as write:
        # Step A: the one generation snapshot every commit of this look is judged against, taken BEFORE decide.
        snapshot = _look_snapshot(write, programs)
        # Step B: settle a crashed look's own external actuations before this look may act.
        history = attempted_actions(directory, allocator=write)
        recovered = _recover_external(write, history, state, now, look_id, next_slot)
        if recovered:
            history = attempted_actions(directory, allocator=write)
        reconcile_actions(state, history)
        observe(programs, running, state, counts)
        if "priced_cells" in prices:
            prices["priced_cells"] = unseen_priced_cells(prices["priced_cells"], state, now)
        initial = _timed(timings["build_problem"], "initial", build_problem, windows, programs, prices, state, now)
        if "priced_cells" in prices or "overhead_history" in prices:
            initialize_line_credit(initial, state, history, prices.get("overhead_history"))
            prices.setdefault("notes", []).extend(
                f"{p['words']}: {note}" for p in initial["programs"] for note in p.get("notes", [])
                if "historical" in note or "reconstruction" in note)
        spend = prices.get("spend", {p["key"]: p["measured_spend"] for p in initial["programs"]})
        update_credits(initial, state, spend, since=state.get("last_look_at", now))
        cap_debits = prices.get("spend", {p["key"]: p["cap_debits"] for p in initial["programs"]})
        for key, amounts in cap_debits.items():
            saved = state["programs"].setdefault(key, {})
            for wid, value in amounts.items():
                value = value.get("value", 0) if isinstance(value, dict) else value
                if number(value):
                    saved.setdefault("cap_spend", {})[wid] = saved.setdefault("cap_spend", {}).get(wid, 0) + value
        problem = _timed(timings["build_problem"], "final", build_problem, windows, programs, prices, state, now)
        for p in problem["programs"]:
            p["can_act"] = can_act(state, p)
        mixed = any(p["can_act"] for p in problem["programs"]) and any(not p["can_act"] for p in problem["programs"])
        if mixed:
            for p in problem["programs"]:
                if not p["can_act"]:
                    p["preview_only"] = True
        hard_accounts, watch_accounts = set(), set()
        apply_rules(problem, state, hard_accounts=hard_accounts, watch_accounts=watch_accounts)
        apply_login_stands(problem, state, running)
        # Step C: the look's own closures commit first; nothing is sent if the store refuses them.
        look_rows = record_look(problem, now, hard_accounts=hard_accounts, watch_accounts=watch_accounts,
                                allocator=write)
        post_record_version = (look_rows.get("*") or {}).get("version")
        last = latest_record(directory, state, store=write.store)
        fresh_logins = {}
        allocation = decide(problem, last.get("allocation"), fresh_logins=fresh_logins, timings=timings["solves"])
        allocation["mode"] = "frozen" if state.get("frozen") else state["mode"]
        allocation["notes"].extend(prices.get("notes", []))
        allocation["notes"].extend(
            f"{w['id']}: stale or past-reset reading; unmeasured for this look, no decision uses it"
            for w in problem["windows"] if window_stale(w, now))
        allocation["notes"].extend(f"{p['words']}: {note}" for p in problem["programs"] for note in p.get("notes", []))
        allocation["needs_you"].extend(recovered)
        allocation["needs_you"].extend(
            f"{p['words']}: its demand section is unreadable ({p['demand_error']}); planned as today until it is fixed"
            for p in problem["programs"] if p.get("demand_error"))
        allocation["notes"].extend(f"Unresolved seat: {entry.get('entry')} in {entry.get('where')}"
                                    for entry in programs.get("unresolved", []))
        if programs.get("statements_read_at") is not None:
            age = max(0, now - programs["statements_read_at"])
            allocation["notes"].append(f"statements age: {age / 60:.1f} min")
            if age > 3600:
                allocation["needs_you"].append(f"statements are {age / 3600:.2f} h old; last good statements still stand")
        context = copy.deepcopy(prices.get("context") or {
            "now": now, "windows": problem["windows"], "rates": prices.get("rates", {}),
            "multipliers": {(r["program"], r["pool"]): {"value": r["m"], "label": r["label"]}
                            for r in prices.get("multipliers", {}).get("rows", [])},
            "seed": problem["seed"], "runs": 200, "horizon_hours": problem["horizon_hours"]})
        context["programs"] = copy.deepcopy(problem["programs"])
        context["windows"] = copy.deepcopy(problem["windows"])
        record = {"look": now, "look_id": look_id, "allocation": allocation, "actions": [], "paragraph": "",
                  "problem": problem, "context": context, "evaluator_context": context,
                  "programs": programs, "statements": copy.deepcopy(prices.get("statements")),
                  "inputs": prices.get("input_basis", {}), "fresh_logins": fresh_logins, "timings": timings}
        cfg = problem["language"]["defaults"]
        previous_ids = {}
        for a in sorted(history, key=lambda a: (a["at"], a["id"])):
            previous_ids[a["key"]] = a["id"]
        preferred = copy.deepcopy(allocation)
        for row in allocation["programs"]:
            p = next(p for p in problem["programs"] if p["key"] == row["key"])
            forecast = allocation.get("solver", {}).get("forecasts", {}).get(p["key"]) or []
            keep_stable(row, p, cfg, now, windows=problem["windows"], period0=forecast[0] if forecast else None)
        enforce_seat_caps(problem, allocation, preferred=preferred, fresh_logins=fresh_logins)
        # Step D and E act; the steer commit carries the whole pre-decide generation as its witnesses.
        perform_login_switches(record, path, problem, running, state, history, last, fresh_logins,
                               hard_accounts, crash=crash, write=write, look_id=look_id,
                               snapshot=snapshot, next_slot=next_slot, now=now)
        compiled_roots = {p["key"]: p.get("program") for p in programs["programs"]}
        perform_overhead_notices(record, path, problem, history, last, running=running,
                                 state=state, compiled_roots=compiled_roots)
        flush_manager_notices(record, path, state, history, crash=crash, write=write, look_id=look_id,
                             next_slot=next_slot, now=now)
        for row in allocation["programs"]:
            p = next(p for p in problem["programs"] if p["key"] == row["key"])
            saved = state["programs"][p["key"]]
            if row["state"] == "starting" and p.get("start"):
                arguments = list(p["start"])
                after = allocation_fields(row)
                ident = semantic_action("start", p["key"], after, arguments)
                run_arguments = (arguments + ["--json"]
                                 if arguments and arguments[0] in ("quick", "launch") and "--json" not in arguments
                                 else arguments)
                if saved.get("start_attempted") or ident == previous_ids.get(p["key"]):
                    row.update(state="waiting", lines=0, seats={}, role_seats={})
                    row["why"] += "; a previous start was attempted; it is never resent"
                    allocation["needs_you"].append(
                        f"{p['words']}: inspect the previous start receipt; the allocator will not resend it")
                    continue
                action = {"id": ident + ":dry", "kind": "start", "key": p["key"], "words": p["words"],
                          "program": p.get("program"), "at": now,
                          "arguments": run_arguments + ([] if "--dry-run" in run_arguments else ["--dry-run"]),
                          "text": "", "after": after, "attempted": False, "dry_run": True}
                record_action(record, path, action, execute=True)
                result = action.get("result", {})
                if result.get("exit_code") != 0:
                    allocation["needs_you"].append(f"{p['words']}: start dry run refused: " +
                                                   (result.get("stderr") or result.get("stdout") or
                                                    result.get("error") or "unknown result").strip())
                    row["state"] = "waiting"
                    continue
                real = {**action, "id": ident, "arguments": run_arguments, "dry_run": False,
                        "attempted": can_act(state, p), "real_attempt": can_act(state, p)}
                real.pop("result", None)
                if real["attempted"]:
                    real["result"] = _witnessed_effect(
                        write, kind="start", subject=p["key"], program=p.get("program"),
                        look_id=look_id, slot=next_slot(), arguments=run_arguments, snapshot=snapshot, now=now)
                record_action(record, path, real, execute=False)
                if real["attempted"]:
                    saved["start_attempted"] = True
                    if real.get("result", {}).get("exit_code") == 0:
                        saved["started_root"] = real["result"].get("started_root")
                        real["started_root"] = saved["started_root"]
                        if not saved["started_root"]:
                            allocation["needs_you"].append(
                                f"{p['words']}: the start succeeded but its new root was not printed in a known receipt")
                    else:
                        row.update(state="waiting", lines=0, seats={}, role_seats={})
                        allocation["needs_you"].append(f"{p['words']}: start refused or unconfirmed; never resent: " +
                                                       str(real.get("result")))
                    if crash:
                        crash("after_action")
                continue
            change = change_for(row, p, now)
            if change is None:
                continue
            row["steer"] = compose_steer(change)
            after = delivered_fields(row, p)
            forced = forced_accounts(p, problem["windows"], {**row, **after})
            exceptional = (change["verb"] == "pause" or bool(forced) or
                           bool(forbidden_assignments(p, p["current"])))
            last_at = saved.get("last_steer_at")
            if not exceptional and number(last_at) and now - last_at < cfg["dwell_minutes"] * 60:
                row["changes"].append({"what": "the dwell holds this line", "applies_at": "next launch"})
                continue
            # The identity covers the whole semantic act, so an identical retry is skipped and a
            # changed decision can never collide with the previous directive's payload hash.
            ident = "steer:" + digest({"kind": "steer", "key": p["key"], "verb": change["verb"],
                                       "after": after, "why": change["why"],
                                       "words": p["words"]})[:24]
            if ident == previous_ids.get(p["key"]):
                row["changes"].append({"what": "sent, not yet confirmed; never resent", "applies_at": "next launch"})
                continue
            action = {"id": ident, "kind": "steer", "key": p["key"], "words": p["words"],
                      "at": now, "text": row["steer"], "why": row["why"], "after": after,
                      "before": allocation_fields(p["current"]),
                      "credit_at_change": copy.deepcopy(saved.get("credit_hours", {})),
                      "line_credit_at_change": copy.deepcopy(saved.get("line_credit_hours", {})),
                      "wait": ({**row["wait"], "account": row["wait"].get("account") or p["rule"].get("account")}
                               if row["wait"] else None),
                      "attempted": can_act(state, p)}
            if action["attempted"]:
                directive, seats = _directive_from_change(change, look_id)
                steer_slot = next_slot()
                actuation = ActuationRecord(
                    actuation_id=ident, look_id=look_id, slot=steer_slot, kind="steer",
                    subject=change["program"], mode="live",
                    line_changed=1 if saved.get("lines") != row["lines"] else 0,
                    seat_changed=1 if _action_seat_change(after, saved) else 0,
                    credit_at_change=copy.deepcopy(action["credit_at_change"]),
                    line_credit_at_change=copy.deepcopy(action["line_credit_at_change"]),
                    detail={"why": row["why"], "loop_mode": state["mode"]}, at=now)
                policy, _directive, _actuation, msg = write.commit_directive_and_notify(
                    program=change["program"], directive=directive, seats=seats,
                    directive_id=ident, actuation_id=ident, actuation=actuation,
                    look_id=look_id, slot=steer_slot, message_body=row["steer"],
                    message_key=f"alloc:look:{ident}", source="allocator_loop",
                    updated_by="allocator_loop", now=now, **_policy_fields(write, change["program"], change),
                    expected_policy_version=_witness(snapshot, p, "policy_version"),
                    expected_directive_id=_witness(snapshot, p, "directive_id"),
                    expected_queue_version=_witness(snapshot, p, "queue_version"),
                    expected_hold_id=_witness(snapshot, p, "hold_id"),
                    expected_hold_version=_witness(snapshot, p, "hold_version", _UNSET),
                    expected_ladders_revision=snapshot.get("ladders_revision", _UNSET),
                    expected_budget_revision=snapshot.get("budget_revision", _UNSET),
                    caller_conductor_session=_witness(snapshot, p, "caller"))
                action["receipt"] = {"delivery_state": "pending", "mail_id": f"M-{msg['id']}",
                                     "message_id": msg["id"]}
                action["policy"] = policy
            record_action(record, path, action, execute=False)
            if action["attempted"]:
                saved["previous_allocation"] = allocation_fields(p["current"])
                if saved.get("lines") != row["lines"]:
                    saved["credit_at_last_change"] = copy.deepcopy(saved.get("credit_hours", {}))
                    saved["line_credit_at_last_change"] = copy.deepcopy(saved.get("line_credit_hours", {}))
                    saved["line_change_at"] = now
                if _action_seat_change(after, saved):
                    saved["since"] = now
                saved.update(after, last_steer_at=now, wait=copy.deepcopy(action["wait"]))
                if saved.get("pinned_until") and saved["pinned_until"] > now and forced:
                    saved["pinned_allocation"] = copy.deepcopy(after)
                saved["state"] = "paused" if row["state"] in {"paused", "waiting"} else row["state"]
            if action["attempted"] and crash:
                crash("after_action")
    for p in problem["programs"]:
        row = next(r for r in allocation["programs"] if r["key"] == p["key"])
        saved = state["programs"][p["key"]]
        saved["extras_rates"] = {}
        if (row.get("extras_accounts") and not row.get("preview_only") and can_act(state, p) and
                saved.get("lines") == row["lines"] and saved.get("seats") == row["seats"]):
            for wid, parts in cost_profile(p, row, problem["windows"]).items():
                w = next(w for w in problem["windows"] if w["id"] == wid)
                if w["account"] not in row.get("extras_accounts", [w["account"]]):
                    continue
                rate = line_rate(w, now, cfg["aim"])
                if rate is not None:
                    saved["extras_rates"][wid] = max(0, sum(mu for mu, _ in parts) - p["share"] * max(0, rate))
    # Running programs not on the queue are observed, never steered.
    queued = {state["programs"].get(p["key"], {}).get("started_root") or p.get("program") or p["key"]
              for p in programs["programs"]}
    for key in sorted({r.get("program") for r in running.get("sessions", []) if r.get("program")} - queued):
        stray = {"key": key, "words": key, "class": "ordinary", "care": "strict",
                 "current": {"lines": 0}, "rule": {"lines": 0}}
        row = row_template(stray)
        row.update(state="not_on_queue", why="not on Dan's queue; counted in the meters and left alone")
        row["lines"] = (counts or {}).get(key, {}).get("lines") or 0
        allocation["programs"].append(row)
    allocation["actions"] = copy.deepcopy(record["actions"])
    pending = {}
    for action in sorted(history + record["actions"], key=lambda a: (a["at"], a["id"])):
        if action.get("attempted") and action["kind"] == "steer":
            pending[action["key"]] = action
    allocation["due_next"] = [{"key": a["key"], "change": (a.get("text") or "") + (
                                " · not sent; allocation unchanged; never resent" if
                                a.get("receipt", {}).get("delivery_state") == "not sent" else
                                " · sent, not yet confirmed at its boundary"),
                               "at": "next launch", "sent": a["at"]}
                              for a in pending.values()]
    allocation["headline"] = summary_headline(allocation["programs"], allocation["needs_you"])
    record["paragraph"] = plain_paragraph(allocation, record["actions"], state)
    allocation["dry_run_paragraph"] = record["paragraph"]
    used_cockpit = True
    try:
        renderer = importlib.import_module("oc_allocator_cockpit").render
    except ModuleNotFoundError as exc:
        if exc.name != "oc_allocator_cockpit":
            raise
        renderer = fallback_render
        used_cockpit = False
    cockpit_programs = programs
    resolved_demand = {p["key"]: p["demand"] for p in problem["programs"] if "demand" in p}
    if resolved_demand:
        cockpit_programs = copy.deepcopy(programs)
        for p in cockpit_programs["programs"]:
            if p["key"] in resolved_demand:
                p["demand"] = copy.deepcopy(resolved_demand[p["key"]])
    cockpit = renderer(allocation, state, cockpit_programs)
    if not used_cockpit and (state["mode"] == "dry_run" or state.get("frozen")):
        cockpit = cockpit.rstrip() + "\n\n" + record["paragraph"] + "\n"
    # Step F: the look's own files, registered with their exact SHA-256 and size, never a sibling sidecar.
    artifacts = [
        _artifact_record(look_id, "look_snapshot", path, record, now=now),
        _artifact_record(look_id, "problem_input", Path(directory) / "looks" / (stamp + "-problem-input.json"),
                         problem, now=now),
        _artifact_record(look_id, "cockpit_text", Path(directory) / "cockpit.txt",
                         cockpit, now=now, text=True),
    ]
    state.update(last_allocation=str(relative), last_look_at=now)
    if crash:
        crash("before_state")
    final_rows = {row["key"]: row for row in allocation["programs"]}
    ledgers = {}
    for p in problem["programs"]:
        saved = state["programs"][p["key"]]
        entry = {"stand_since": saved.get("since"), "last_steer_at": saved.get("last_steer_at"),
                 "line_change_at": saved.get("line_change_at"),
                 "line_credit_initialized": 1 if saved.get("line_credit_initialized") else 0}
        if "demand" in p:
            row = final_rows[p["key"]]
            live = program_has_live_session(p["key"], compiled_roots.get(p["key"]), saved, running)
            lines = row["lines"] if row["state"] in {"running", "starting"} and live else 0
            timeline = saved.setdefault("demand_exposure", [])
            timeline.append([now, lines])
            saved["demand_exposure"] = [entry for entry in timeline if entry[0] >= now - 14 * 86400]
            entry["demand_exposure"] = copy.deepcopy(saved["demand_exposure"])
        if saved.get("window_ledger"):
            entry["window_ledger"] = copy.deepcopy(saved["window_ledger"])
        ledgers[p["key"]] = entry
    # Step G: typed notices the cockpit reads without reparsing prose.
    notices = _notice_records(allocation, record.get("manager_recommendations") or {},
                              record.get("manager_notice_margins") or {}, look_id, now)
    # Step H: the one atomic checkpoint, last; the cursor, ledgers, notices and loop metadata move together.
    with open_allocator(allocator) as write:
        write.commit_look_checkpoint(
            expected_look_version=post_record_version, look_id=look_id, now=now, look_at=now,
            spend_cursor_at=now, spend_started_at=state["spend_cursor"].get("started_at"),
            next_spend_seen=state["spend_cursor"].get("seen"),
            login_stands=state.get("login_stands") or {},
            chatgpt_edge_anchor=state.get("chatgpt_edge_anchor"),
            chatgpt_edge_reset_at=state.get("chatgpt_edge_reset_at"),
            programs=ledgers, notices=notices, artifacts=artifacts)
    return record, state, cockpit


# @beacon[
#   id=oc-allocator-loop@read_telemetry,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Prepares one read-only snapshot in its owning thread before awaiting compiled demand inputs; all reports share its material and return out-of-band wall timings with reserve pricing kept separate.,
# ]
def read_telemetry(programs, since, now, *, exposure=None):
    """Only Stage 1 functions query and price the read-only ledger.

    [ap:MSRRLF] permits B's private priced-cell seam until it gains a public
    function: overlapped calls retain their ids and use the long-window quota fit.
    Demand uses the same prepared snapshot and each compiled block's own priors
    and constants. Raw speed members and reserve prices remain independent.
    The live collector may supply a Future of (programs, exposure): preparation
    runs first, then demand waits for compile on this same connection and thread.
    Ordinary callers still pass and receive dictionaries.
    """
    import sqlite3
    from contextlib import closing
    telemetry = importlib.import_module("allocator_telemetry")
    timings = {}
    with closing(sqlite3.connect(Path(os.environ.get("OC_USAGE_DB", str(telemetry.DEFAULT_DB))).expanduser(
            ).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        prepared = _timed(timings, "telemetry.prepare", telemetry.prepare_snapshot,
                          db, now - 14 * 86400, now, cells_since=since, reserve_since=now - 7 * 86400)
        result = {}
        for key, reader in (("rates", telemetry.seat_rates), ("speed", telemetry.seat_speed),
                            ("multipliers", telemetry.program_multipliers), ("reserve", telemetry.daily_reserve)):
            result[key] = _timed(timings, "telemetry." + key, reader, db,
                                 now - (7 if key == "reserve" else 14) * 86400, now,
                                 prepared=prepared["reserve" if key == "reserve" else "long"])
        result["priced_cells"] = prepared["priced_cells"]
        if isinstance(programs, Future):
            programs, exposure = _timed(timings, "telemetry.wait_for_compile", programs.result)
        demand_programs = {}
        norm = lambda value: str(value).replace("-", " ").replace("_", " ").casefold()
        for p in programs.get("programs", []):
            if "demand" not in p:
                continue
            block = p["demand"]
            demand_programs[p["key"]] = {
                "root": p.get("program"),
                "primary_roles": p["ladders"].get("implementers", {}).get("roles", []),
                "conductor_roles": next((ladder.get("roles", []) for ladder in p["ladders"].values()
                                          if any(norm(role) == "conductor" for role in ladder.get("roles", []))), []),
                "prior": block["prior"], "constants": block["constants"]}
        reader = getattr(telemetry, "program_demand", None)
        if demand_programs and reader is not None:
            result["demand"] = _timed(timings, "telemetry.demand", reader, db, now - 14 * 86400, now,
                                      programs=demand_programs, exposure=exposure or {}, prepared=prepared["long"])
        return _TimedInputs(result, timings=timings)


# @beacon[
#   id=oc-allocator-loop@read_statements,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Read the compiled statements through their one launcher owner, which composes them from engine.sqlite3 and each program root's own notes; a failed read raises rather than falling back to a stored statements file.,
# ]
def read_statements(directory):
    """The live statements document; a failed read is an error, never a stored copy."""
    try:
        return _launch(["allocator_statements", "read"])
    except Exception as exc:
        raise ValueError(f"the allocator statements reader failed: {exc}") from exc


# @beacon[
#   id=oc-allocator-loop@read_live,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Concurrently gather live look inputs: observe_running (subprocess oc.sh view --running --json --no-workflowy, swallowing exceptions into empty attribution, joined onto fail-closed Room execution), oc.sh allocator_statements read + compile_programs, oc.sh usage --json, direct ?mode=ro $OC_USAGE_DB telemetry (swallowing sqlite3/OSError), today's OpenRouter cash via oc.sh usage_db query (swallowed), subscriptions.json (_ledger_settings, swallowed) and Monte Carlo option_ratios.,
# ]
def read_live(args, state):
    """Collect independent fresh readers concurrently, then join their dependencies.

    SQLite is opened, prepared, consumed and closed in its own worker thread.
    The migrating cash CLI runs only after that worker finishes. Diagnostics
    ride on a dict attribute so no join, price hash or saved input gains a key.
    Without a labelled --running fixture the observation is Room's: an engine that cannot answer
    raises, because no observation and nothing running are different facts.
    """
    started = time.perf_counter()
    timings = {}
    now = args.now if args.now is not None else time.time()
    statements = _timed(timings, "statements.file", read_json, args.statements) if args.statements else None
    def telemetry_inputs(programs):
        if not any("demand" in p for p in programs["programs"]):
            return programs, None
        copied, exposure = copy.deepcopy(programs), {}
        for p in copied["programs"]:
            if "demand" in p:
                saved = state.get("programs", {}).get(p["key"], {})
                p["program"] = saved.get("started_root") or p.get("program")
                exposure[p["key"]] = copy.deepcopy(saved.get("demand_exposure", []))
        return copied, exposure

    def observe_running():
        # A labelled fixture is used exactly as given; live execution always comes from Room, and an
        # unreadable engine raises here so the look never acts on an empty answer (see room_execution).
        if args.running:
            value = read_json(args.running)
            valid = (isinstance(value, dict) and value.get("status") != "error" and
                     isinstance(value.get("sessions"), list))
            if not valid:
                raise ValueError(f"the running fixture {args.running} is not a running envelope")
            return value, True, []
        try:
            seat_attribution = _launch(["view", "--running", "--json", "--no-workflowy"])
        except Exception as exc:  # attribution is optional; Room alone decides what is running
            seat_attribution = {"sessions": [], "notes": [f"seat attribution unreadable: {exc}"]}
        return room_execution(attribution=seat_attribution), True, []

    if args.programs:
        programs = _timed(timings, "programs.file", read_json, args.programs)
        telemetry_programs, exposure = telemetry_inputs(programs)
    else:
        telemetry_programs, exposure = Future(), None
    with ThreadPoolExecutor(max_workers=3) as readers:
        running_read = readers.submit(_timed, timings, "running", observe_running)
        usage_read = (readers.submit(_timed, timings, "usage", read_json, args.usage) if args.usage else
                      readers.submit(_timed, timings, "usage", _launch, ["usage", "--json"])) if not args.windows else None
        if args.prices:
            prices_read = readers.submit(_timed, timings, "prices.file", read_json, args.prices)
        else:
            kwargs = {"exposure": exposure} if exposure is not None else {}
            cursor_at = (state.get("spend_cursor") or {}).get("at")
            if cursor_at is None:
                cursor_at = state.get("last_look_at", now)
            prices_read = readers.submit(_timed, timings, "telemetry", read_telemetry, telemetry_programs,
                                         cursor_at - SPEND_OVERLAP_SECONDS, now, **kwargs)
        try:
            if not args.programs:
                statements = statements or _timed(timings, "statements", read_statements, state_dir())
                programs = _timed(timings, "compile", importlib.import_module("oc_allocator_compile").compile_programs,
                                  statements, {}, str(ROOT / "agents" / "agent"))
                telemetry_programs.set_result(telemetry_inputs(programs))
        except BaseException as exc:
            if isinstance(telemetry_programs, Future) and not telemetry_programs.done():
                telemetry_programs.set_exception(exc)
            raise
        import sqlite3
        try:
            prices = prices_read.result()
        except (sqlite3.Error, OSError) as exc:
            if args.prices:
                raise
            prices = {"notes": [f"telemetry unreadable: {exc}; rates stay unmeasured and nothing pauses for it"]}
        timings.update(getattr(prices, "timings", {}))
        running, running_observed, running_notes = running_read.result()
        if running_notes:
            prices.setdefault("notes", []).extend(running_notes)
        usage = usage_read.result() if usage_read is not None else None
    programs.setdefault("seat_caps", copy.deepcopy(importlib.import_module("oc_allocator").STANDING_SEAT_CAPS))
    # The problem join matches all observations against recorded working seats.
    # Queue membership alone is not evidence that a session is already booked.
    prices["running"] = running
    prices["remaining_hours"] = importlib.import_module("oc_allocator").DEFAULT_REMAINING_HOURS
    if args.windows:
        windows = _timed(timings, "windows.file", read_json, args.windows)
    else:
        windows_module = importlib.import_module("allocator_windows")
        allocator = importlib.import_module("oc_allocator")
        weights = {}
        for day in prices.get("reserve", {}).get("rows", []):
            for row in day.get("accounts", []):
                amount = row["pool_units"].get("value")
                if number(amount):
                    weights[row["pool"]] = weights.get(row["pool"], 0) + amount
        cash = {}
        # Today's cash includes all seats, not just programs.
        if not args.prices:
            try:
                ledger = _timed(timings, "cash", _launch, ["usage_db", "query", "SELECT billing_account, SUM(source_cost_usd) AS spend "
                                 "FROM calls WHERE provider='openrouter' AND timestamp >= "
                                 + str(int(now // 86400) * 86400) + " GROUP BY billing_account", "--json"])
                cash = {a["id"]: 0 for a in usage.get("subscriptions", {}).get("accounts", [])
                        if a.get("provider") == "openrouter"}
                for row in ledger if isinstance(ledger, list) else ledger.get("rows", []):
                    cash["openrouter:" + (row.get("billing_account") or "main")] = row["spend"]
            except Exception as exc:
                prices.setdefault("notes", []).append(f"cash spend is unmeasured: {exc}")
        provider_data = copy.deepcopy(importlib.import_module("allocator_providers").load_provider_data())
        for key in ("claude_reserve_points_a_day", "openrouter_dollars_a_day"):
            if key in programs.get("pools", {}):
                provider_data["defaults"][key] = programs["pools"][key]
        windows = _timed(timings, "windows", windows_module.build_windows,
            usage, now=now, ledger_settings=allocator._ledger_settings(), provider_data=provider_data,
            reserve_weights=weights, reserve_account=running.get("claude_default_for_new_work"), cash_spend=cash)
    counts = {}
    counts_started = time.perf_counter()
    if not args.running and running_observed:
        try:
            actuation = importlib.import_module("allocator_actuation")
        except ModuleNotFoundError:
            pass
        else:
            roots = {p["key"]: p["program"] for p in programs["programs"] if p.get("program")}
            roots.update({r["program"]: r["program"] for r in running.get("sessions", []) if r.get("program")})
            for key, root in sorted(roots.items()):
                counts[key] = _timed(timings, "counts." + key, actuation.count_lines_from_running, root, running)
    timings["counts"] = time.perf_counter() - counts_started
    timings["counts_source"] = ("fixture running input; no live line count reads" if args.running else
                                "the look's one Room observation")
    prices = chatgpt_same_plan_priors(prices, windows, programs)
    if not args.prices:
        try:
            evaluator = importlib.import_module("oc_allocator_price")
        except ModuleNotFoundError:
            prices.setdefault("notes", []).append("the evaluator is not built yet; audit option ratios are not measured")
        else:
            preview = _timed(timings, "build_problem.preview", build_problem, windows, programs, prices, state, now)
            context = {"now": now, "windows": preview["windows"], "rates": prices.get("rates", {}),
                       "multipliers": {(r["program"], r["pool"]): {"value": r["m"], "label": r["label"]}
                                       for r in prices.get("multipliers", {}).get("rows", [])},
                       "seed": 1, "runs": 200, "horizon_hours": 168}
            prices["context"] = context
            for p in programs["programs"]:
                inputs = _timed(timings, "option_ratios." + p["key"], evaluator.option_ratios, p, context)
                prices.setdefault("programs", {}).setdefault(p["key"], {}).update(
                    {k: inputs[k] for k in ("options", "prices", "speed")})
                # These describe role by model pricing, not a program-specific
                # decision. Shared ladders must not repeat them for every program.
                notes = prices.setdefault("notes", [])
                for note in inputs.get("fallbacks", []):
                    if note not in notes:
                        notes.append(note)
    prices["input_basis"] = {
        "windows": str(args.windows) if args.windows else "live Stage 1 windows",
        "programs": str(args.programs) if args.programs else "live statements compiled by G2",
        "prices": str(args.prices) if args.prices else "live Stage 1 telemetry",
        "running": str(args.running) if args.running else "live running envelope",
    }
    prices["statements"] = copy.deepcopy(statements)
    timings["read_live"] = time.perf_counter() - started
    return windows, programs, _TimedInputs(prices, timings=timings), running, counts, now


def _previous_allocation(key, record):
    """The allocation the current one replaced: the recorded look's own pre-decision current block."""
    problem = record.get("problem") or {}
    for program in problem.get("programs") or []:
        if key not in (program.get("key"), program.get("program"), program.get("words")):
            continue
        current = program.get("current") or {}
        restored = {name: copy.deepcopy(current[name]) for name in
                    ("lines", "seats", "role_seats", "audit_level", "final_audit", "logins")
                    if current.get(name) is not None}
        if current.get("sensitive") is not None:
            restored["sensitive"] = copy.deepcopy(current["sensitive"])
        if restored:
            return restored
    return None


# @beacon[
#   id=oc-allocator-loop@persist_loop_state,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Write the loop's control fields (mode, freeze, acting_on, ChatGPT edge anchor/reset, login_stands) to alloc_look_state through Allocator.open().set_loop_state; used by main for act/freeze/go/undo while perform_look uses commit_look_checkpoint.,
# ]
def _persist_loop_state(state):
    """Write the loop's control fields through the Allocator's sole writer; no file is touched."""
    from engine.alloc import Allocator
    with Allocator.open() as write:
        return write.set_loop_state(
            loop_mode=state.get("mode", "dry_run"), loop_frozen=1 if state.get("frozen") else 0,
            acting_on=list(state.get("acting_on") or []),
            chatgpt_edge_anchor=state.get("chatgpt_edge_anchor"),
            chatgpt_edge_reset_at=state.get("chatgpt_edge_reset_at"),
            login_stands=state.get("login_stands") or {})


# @beacon[
#   id=oc-allocator-loop@main_run,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Runs one locked look from live readers or explicitly labelled fixture files; journals actions before submission and writes state last with dry run at install.,
# ]
def main_run(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh allocator run", description="One look in the current mode.")
    for name in ("windows", "programs", "prices", "usage", "running", "statements"):
        parser.add_argument("--" + name, help=f"read {name} from this labelled input file")
    parser.add_argument("--now", type=float, help="look time in epoch seconds, for a reproducible fixture")
    args = parser.parse_args(argv)
    directory = state_dir()
    try:
        with LookLock(directory):
            state = _load_loop_state()
            windows, programs, prices, running, counts, now = read_live(args, state)
            if not any(number(w.get("used")) and number(w.get("limit", w.get("size"))) for w in windows):
                print("run: no meter readable at all", file=sys.stderr)
                return 2
            _record, _state, cockpit = perform_look(windows, programs, prices, running, state, directory,
                                                   now, counts=counts)
            print(cockpit, end="")
            return 0
    except BlockingIOError:
        print("run: another look holds the lock")
        return 3
    except (ImportError, ValueError, OSError) as exc:
        print(f"run: {exc}", file=sys.stderr)
        return 2


# @beacon[
#   id=oc-allocator-loop@timer,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Installs, removes or reports ~/.config/systemd/user/opencode-allocator.{service,timer} (15-minute calendar; never changes acting mode). Installed on neither manager at 28dab6a91.,
# ]
def timer(action):
    unit = "opencode-allocator"
    def systemctl(*args):
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=60)
    if action == "install":
        UNIT_DIR.mkdir(parents=True, exist_ok=True)
        (UNIT_DIR / f"{unit}.service").write_text(
            "[Unit]\nDescription=The seat allocator's look\n\n[Service]\nType=oneshot\n"
            f"ExecStart=/bin/bash \"{LAUNCHER}\" allocator run\nTimeoutStartSec=0\n", encoding="utf-8")
        (UNIT_DIR / f"{unit}.timer").write_text(
            "[Unit]\nDescription=The seat allocator every fifteen minutes\n\n[Timer]\n"
            "OnCalendar=*-*-* *:00,15,30,45:00\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n",
            encoding="utf-8")
        for command in (["daemon-reload"], ["enable", "--now", f"{unit}.timer"]):
            result = systemctl(*command)
            if result.returncode:
                print((result.stderr or result.stdout).strip())
                return result.returncode
        print("installed the allocator timer; its mode is unchanged")
    elif action == "remove":
        result = systemctl("disable", "--now", f"{unit}.timer")
        for suffix in ("service", "timer"):
            (UNIT_DIR / f"{unit}.{suffix}").unlink(missing_ok=True)
        systemctl("daemon-reload")
        print("removed the allocator timer; its state and records stay")
    else:
        result = systemctl("list-timers", "--all", f"{unit}.timer")
        print((result.stdout or result.stderr).strip())
        return result.returncode
    return 0


# @beacon[
#   id=oc-allocator-loop@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Applies modes and six-hour undo under the existing look lock with indexed action recovery and the shared capped-seat recheck; a definitely unsent undo preserves the serving allocation.,
# ]
def main(argv=None):
    """Mode commands and journaled undo; freeze leaves only login recommendations.

    Clearing the ChatGPT anchor makes the next acting look a first period edge,
    even if freeze and go occur between timer looks. A definitely unsent undo
    keeps Dan's requested pin but does not claim its allocation was delivered.
    Recovery backfills once under this lock, then never opens historical looks;
    undo alone still reads the latest allocation for its existing decision.
    """
    parser = argparse.ArgumentParser(prog="oc.sh allocator")
    verbs = parser.add_subparsers(dest="verb", required=True)
    act = verbs.add_parser("act", help="act on these queue roots or words, or all")
    act.add_argument("programs", nargs="*")
    act.add_argument("--all", action="store_true")
    verbs.add_parser("freeze", help="keep looking; only login recommendations may go to the Manager")
    verbs.add_parser("go", help="return to the mode before freeze")
    undo = verbs.add_parser("undo", help="restore the previous allocation and pin it six hours")
    undo.add_argument("program")
    schedule = verbs.add_parser("timer", help="the systemd user timer")
    schedule.add_argument("action", choices=("install", "remove", "status"))
    args = parser.parse_args(argv)
    if args.verb == "timer":
        return timer(args.action)
    directory = state_dir()
    try:
        with LookLock(directory, wait=True):
            state = _load_loop_state()
            reconcile_actions(state, attempted_actions(directory))
            if args.verb == "act":
                if not args.all and not args.programs:
                    parser.error("act needs queue roots or words, or --all")
                state.update(mode="acting", acting_on=["*"] if args.all else args.programs)
                text = "acting on all" if args.all else "acting on " + ", ".join(args.programs)
            elif args.verb == "freeze":
                state["frozen"] = True
                state["chatgpt_edge_anchor"] = None
                # Do not recover a pre-freeze crashed look's old anchor.
                state["chatgpt_edge_reset_at"] = time.time()
                text = "frozen; looks continue; only login recommendations may go to the Manager"
            elif args.verb == "go":
                state["frozen"] = False
                text = ("dry run" if state["mode"] == "dry_run" else "acting on all" if
                        "*" in state["acting_on"] else "acting on " + ", ".join(state["acting_on"]))
            else:
                record = latest_record(directory, state)
                allocation = record.get("allocation", {})
                row = next((p for p in allocation.get("programs", []) if
                            args.program in {p["key"], p["words"]}), None)
                key = row["key"] if row else args.program
                saved = state["programs"].get(key, {})
                previous = saved.get("previous_allocation") or _previous_allocation(key, record)
                if previous is None:
                    print(f"undo: no previous allocation for {args.program}")
                    return 2
                now = time.time()
                cfg = record["problem"]["language"]["defaults"]
                saved.update(pinned_until=now + cfg["seat_stand_hours"] * 3600,
                             pinned_allocation=copy.deepcopy(previous))
                undo_not_sent = False
                undo_policy_error = None
                # Undo uses the same post-override cap owner as a normal look.
                # Its recorded observations stay booked until the next look.
                cap_problem = copy.deepcopy(record["problem"])
                cap_problem["now"] = now
                for program in cap_problem["programs"]:
                    current = state["programs"].get(program["key"], {})
                    program["current"] = {**program["current"], **allocation_fields(current)}
                    program["state"] = current.get("state", program["state"])
                book_seat_caps(cap_problem, {"occupied_seats": cap_problem.get("seat_cap_occupied", {})})
                cap_allocation = copy.deepcopy(allocation)
                for candidate in cap_allocation.get("programs", []):
                    current = state["programs"].get(candidate["key"], {})
                    candidate.update(allocation_fields(current))
                    candidate["state"] = current.get("state", candidate["state"])
                    if candidate["key"] == key:
                        candidate.update(copy.deepcopy(previous), state="running",
                                         why="Dan undoes the last change and pins the previous allocation for six hours")
                enforce_seat_caps(cap_problem, cap_allocation)
                restored = next((r for r in cap_allocation.get("programs", []) if r["key"] == key), None)
                if restored:
                    previous = allocation_fields(restored)
                    saved["pinned_allocation"] = copy.deepcopy(previous)
                if row and row["state"] != "not_on_queue" and can_act(state, row):
                    p = next(p for p in record["problem"]["programs"] if p["key"] == key)
                    restored = restored or {**row, **copy.deepcopy(previous), "state": "running",
                                            "why": "Dan undoes the last change and pins the previous allocation for six hours"}
                    change = change_for(restored, {**p, "current": allocation_fields(saved)}, now)
                    if change:
                        from engine.alloc import Allocator
                        ident = "directive:" + digest({"kind": "undo", "key": key, "at": now})[:24]
                        directive, seats = _directive_from_change(change, "undo:" + ident)
                        with Allocator.open() as write:
                            policy, directive_row, _actuation, message = write.commit_directive_and_notify(
                                program=change["program"], directive=directive, seats=seats,
                                directive_id=ident,
                                actuation_id="actuation:" + ident.removeprefix("directive:"),
                                look_id="undo:" + ident, slot=0, message_body=compose_steer(change),
                                message_key=f"alloc:undo:{key}:{ident}", source="dan", updated_by="dan",
                                now=now, **_policy_fields(write, change["program"], change))
                            write.set_queue_entry(
                                queue_key=saved.get("queue_key") or key,
                                pinned_directive_id=directive_row["directive_id"],
                                pinned_until=now + cfg["seat_stand_hours"] * 3600, now=now,
                                updated_by="dan")
                        saved.update(copy.deepcopy(previous), last_steer_at=now)
                text = f"restored {args.program}; pinned for six hours"
                if not undo_not_sent and undo_policy_error:
                    text += f"; its allocator policy was not written ({undo_policy_error})"
            _persist_loop_state(state)
            print(text)
            return 0
    except BlockingIOError:
        print(f"{args.verb}: the state lock stayed busy for five minutes", file=sys.stderr)
        return 3
