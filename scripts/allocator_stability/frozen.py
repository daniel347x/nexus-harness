"""Promoted reconstruction seams from Leg 25's frozen-look driver.

Source: [ap:TQEPPP], leg25/evidence/leg25_look_timing.py:
reconstruct_state, reconstruct_prices, reconstruct_running and seed_memory.
The original scratch tool remains untouched. Changes here support older records
without a compiled-program envelope, preserve recorded debit and overhead data,
and carry the *whole* dry-run state rather than just login memory.

This module is also the one JSON codec for typed tuple dictionary keys: a typed
``(seat, ladder)`` or ``(seat, account)`` key becomes one tagged text key on
disk and is restored to its tuple by :func:`load`, while an ordinary string key
keeps its bytes unless it starts with the tag, which is escaped.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path

from engine.alloc.models import Cap, Lookback

# A typed mapping key crosses JSON as one tagged text key: the tag plus the
# key's compact element list. An ordinary string key that begins with the tag
# gains one "s" after it, so the mapping is injective and a tuple key never
# collides with an ordinary string or with a tagged-looking dictionary value.
_TUPLE_KEY = "\u0000tuple\u0000"
_TUPLE_ESCAPE = _TUPLE_KEY + "s"


def _element(value):
    return [_element(item) for item in value] if isinstance(value, tuple) else value


def canonical_key(key):
    """One mapping key as canonical JSON text: a tuple is tagged, a tag-leading string is escaped."""
    if isinstance(key, tuple):
        return _TUPLE_KEY + json.dumps([_element(item) for item in key], ensure_ascii=False,
                                       allow_nan=False, separators=(",", ":"))
    if isinstance(key, str) and key.startswith(_TUPLE_KEY):
        return _TUPLE_ESCAPE + key
    return key if isinstance(key, str) else str(key)


def jsonable(value):
    if isinstance(value, dict):
        return {canonical_key(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, Cap):
        return {"kind": value.kind, "value": value.value, "unit": value.unit}
    if isinstance(value, Lookback):
        return {"duration_seconds": value.duration_seconds}
    return value


def _restore_key(key):
    if not (isinstance(key, str) and key.startswith(_TUPLE_KEY)):
        return key
    rest = key[len(_TUPLE_KEY):]
    if rest.startswith("s"):
        return rest[1:]
    if rest.startswith("["):
        return tuple(_restore_item(item) for item in json.loads(rest))
    raise ValueError(f"Unrecognized tagged mapping key: {key!r}")


def _restore_item(value):
    return tuple(_restore_item(item) for item in value) if isinstance(value, list) else value


def _restore(value):
    if isinstance(value, dict):
        return {_restore_key(key): _restore(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_restore(item) for item in value]
    return value


# @beacon[
#   id=allocator-stability@canonical,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Canonical JSON for the one replay and disk codec: typed tuple dictionary keys are tagged and a tag-leading ordinary string key is escaped, so a typed (seat, ladder) or (seat, account) key round-trips through dump and load with no collision, while a dictionary without a typed key keeps its exact JSON bytes.,
# ]
def canonical(value):
    return json.dumps(jsonable(value), sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def loads(text):
    """Parse canonical text, restoring every tagged mapping key to its typed tuple."""
    return _restore(json.loads(text))


def load(path):
    """Read one canonical file and restore its typed tuple mapping keys."""
    return loads(Path(path).read_text(encoding="utf-8"))


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical(value) + "\n", encoding="utf-8")


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def seed_memory(problem, record):
    stability = problem.get("login_stability") or {}
    comparisons = record.get("login_comparisons") or {}
    return {
        pool: {
            "selected": (stability.get(pool) or {}).get(
                "selected", (comparisons.get(pool) or {}).get("selected")),
            "since": (stability.get(pool) or {}).get("since"),
        }
        for pool in ("claude", "chatgpt")
    }


def reconstruct_state(problem, record):
    """Leg 25's first-state reconstruction; unknown baselines stay labelled."""
    programs = {}
    for p in problem["programs"]:
        current = p.get("current") or {}
        credit = copy.deepcopy(p.get("credit_hours") or {})
        saved = {
            "lines": current.get("lines", 0),
            "seats": copy.deepcopy(current.get("seats") or {}),
            "role_seats": copy.deepcopy(current.get("role_seats") or {}),
            "logins": copy.deepcopy(current.get("logins") or {}),
            "wait": None,
            "credit_hours": credit,
            "credit_at_last_change": copy.deepcopy(credit),
            "line_credit_hours": copy.deepcopy(credit),
            "line_credit_at_last_change": copy.deepcopy(credit),
            "overhead_seats": {},
            "cap_spend": {},
            "state": p.get("state", "queued"),
            "rule": {},
        }
        for name in ("observed_lines", "since", "last_steer_at", "audit_level",
                     "final_audit", "credit_resets", "credit_period_starts"):
            if name in current:
                saved[name] = copy.deepcopy(current[name])
        for name in ("pinned_until", "pinned_allocation"):
            if name in p:
                saved[name] = copy.deepcopy(p[name])
        programs[p["key"]] = saved
    return {
        "schema": "allocator-state/1", "mode": "dry_run", "acting_on": [],
        "frozen": False, "programs": programs, "pools": {},
        "last_allocation": None, "last_moment": {}, "chatgpt_edge_anchor": None,
        "login_stands": seed_memory(problem, record),
    }


def refresh_observations(state, problem, record):
    """Refresh captured facts, never apply a replay proposal as an action."""
    first = reconstruct_state(problem, record)
    new_keys = set()
    for p in problem["programs"]:
        if p["key"] not in state["programs"]:
            new_keys.add(p["key"])
        saved = state["programs"].setdefault(p["key"], first["programs"][p["key"]])
        current = p.get("current") or {}
        for name in ("lines", "observed_lines", "seats", "role_seats", "logins",
                     "since", "last_steer_at", "audit_level", "final_audit"):
            if name in current:
                saved[name] = copy.deepcopy(current[name])
        saved["state"] = p.get("state", saved.get("state", "queued"))
        for name in ("pinned_until", "pinned_allocation"):
            if name in p:
                saved[name] = copy.deepcopy(p[name])
    return new_keys


def reconstruct_running(problem, record):
    comparisons = record.get("login_comparisons") or {}
    # Early looks saved no selector envelope. A unique current login is a
    # labelled inference, not proof of the process-wide observed credential.
    # Missing is not an observed empty session list. book_seat_caps can then
    # retain the recorded aggregate occupancy through prices.occupied_seats.
    result = {"asOf": problem["now"] * 1000}
    for pool, field in (("claude", "claude_default_for_new_work"),
                        ("chatgpt", "chatgpt_active")):
        selected = (comparisons.get(pool) or {}).get("selected")
        if selected is None:
            seen = {(p.get("current", {}).get("logins") or {}).get(pool)
                    for p in problem["programs"]}
            seen.discard(None)
            selected = next(iter(seen)) if len(seen) == 1 else None
        result[field] = selected
    return result


def reconstruct_prices(problem, record, running):
    context = record.get("context") or {}
    multipliers = []
    # The recorded context carries the typed ``(program, account)`` key.
    for (program, pool), value in (context.get("multipliers") or {}).items():
        multipliers.append({
            "program": program, "pool": pool,
            "m": value.get("value", 1) if isinstance(value, dict) else value,
            "label": value.get("label") if isinstance(value, dict) else None,
        })
    programs = {}
    for p in problem["programs"]:
        programs[p["key"]] = {
            name: copy.deepcopy(p[name]) for name in
            ("prices", "options", "speed", "committed_p90", "backlog_line_hours",
             "overhead_seat_hours_per_hour", "multiplier") if name in p
        }
    # The saved problem already has per-window debits. Do not turn two scoped
    # windows on one account into two copies of the same call, as costs rows
    # would. The chain restores these observed fields after each pure join.
    return {
        "programs": programs, "rates": copy.deepcopy(context.get("rates") or {}),
        "multipliers": {"rows": multipliers}, "running": running,
        "in_flight_p90": {w["id"]: w.get("in_flight_p90", 0)
                          for w in problem["windows"]},
        "in_flight_p90_label": "prior",
        "committed_p90": {w["id"]: w.get("committed_p90", 0)
                          for w in problem["windows"]},
        "committed_p90_label": "prior",
        "occupied_seats": copy.deepcopy(problem.get("seat_cap_occupied") or {}),
        "spend": {p["key"]: copy.deepcopy(p.get("measured_spend") or {})
                  for p in problem["programs"]},
    }


def compiled_programs(record, pinned_language):
    problem = record["problem"]
    compiled = copy.deepcopy(record.get("programs") or {
        "schema": "allocator-programs/1",
        "programs": problem["programs"],
        "rules": problem.get("rules", {}),
        "seat_caps": problem.get("seat_caps", {}),
    })
    # These are final-code experiments, not historical-budget reproductions.
    # Early records contain a 10-second pre-solver budget. Use the pinned
    # compiler's language, including its existing 600-second look budget.
    compiled["language"] = copy.deepcopy(pinned_language)
    compiled["horizon_hours"] = problem.get("horizon_hours", 168)
    compiled["seed"] = problem.get("seed", 1)
    for p in compiled["programs"]:
        p.setdefault("role_overrides", {})
        p.setdefault("notes", [])
    return compiled


def restore_observed_debits(problem, captured, spend):
    by_key = {p["key"]: p for p in captured["programs"]}
    for p in problem["programs"]:
        old = by_key[p["key"]]
        p["measured_spend"] = copy.deepcopy(spend.get(p["key"], {}))
        for name in ("cap_debits", "overhead_spend", "overhead_seats"):
            p[name] = copy.deepcopy(old.get(name) or {})


def perturb(record, kind, meter, program):
    """Change exactly one observed input; derived fields are rebuilt later."""
    record = copy.deepcopy(record)
    problem = record["problem"]
    delta = {"kind": kind, "effective": kind == "original"}
    if kind in {"meter_plus", "meter_minus"}:
        w = next((w for w in problem["windows"] if w["id"] == meter), None)
        delta["meter"] = meter
        if w and number(w.get("used")) and number(w.get("limit")):
            before = w["used"]
            w["used"] = max(0.0, before + w["limit"] * .005 *
                            (1 if kind == "meter_plus" else -1))
            delta.update(before=before, after=w["used"], effective=before != w["used"])
    elif kind in {"clock_plus", "clock_minus"}:
        before = problem["now"]
        problem["now"] += 900 * (1 if kind == "clock_plus" else -1)
        record["look"] = problem["now"]
        delta.update(before=before, after=problem["now"], effective=True)
    elif kind == "spend_plus":
        p = next((p for p in problem["programs"] if p["key"] == program), None)
        delta["program"] = program
        if p:
            before = copy.deepcopy(p.get("measured_spend") or {})
            after = {wid: amount * 1.01 if number(amount) else amount
                     for wid, amount in before.items()}
            p["measured_spend"] = after
            # Same observed calls, classified components: a 1% program-spend
            # nudge must not leave Conductor add-backs at the old amount.
            for name in ("cap_debits", "overhead_spend"):
                p[name] = {wid: amount * 1.01 if number(amount) else amount
                           for wid, amount in (p.get(name) or {}).items()}
            delta.update(before=before, after=after, effective=before != after)
    elif kind != "original":
        raise ValueError(f"Unknown perturbation kind: {kind}")
    return record, delta
