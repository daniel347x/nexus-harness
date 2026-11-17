"""Fresh row enumeration and denominators; no stability verdict is imposed."""
from __future__ import annotations

import copy

from .frozen import canonical, digest, number


def decisions(record):
    answer = record.get("allocation") or {}
    programs = {}
    for row in answer.get("programs", []):
        if row.get("state") == "not_on_queue":
            continue
        programs[row["key"]] = {
            "lines": row.get("lines", 0),
            "seats": {name: copy.deepcopy(row.get(name)) for name in
                      ("seats", "role_seats", "audit_level")},
            "logins": copy.deepcopy(row.get("logins") or {}),
            "state": row.get("state"),
            "wait": copy.deepcopy(row.get("wait")),
            "binding_windows": copy.deepcopy(row.get("binding_windows") or []),
        }
    return {
        "programs": programs,
        "targets": {pool: item.get("target") for pool, item in
                    (record.get("login_comparisons") or {}).items()},
        "raw_notices": {key: item.get("signature") for key, item in
                        (record.get("manager_recommendations") or {}).items()},
        "settled_notices": {key: item.get("signature") for key, item in
                            (record.get("settled_recommendations") or {}).items()},
    }


def compare_decisions(a, b):
    a, b = decisions(a), decisions(b)
    rows = []
    program_keys = sorted(a["programs"].keys() | b["programs"].keys())
    for key in program_keys:
        left, right = a["programs"].get(key), b["programs"].get(key)
        for field in ("lines", "seats", "logins", "state", "wait", "binding_windows"):
            before = (left or {}).get(field)
            after = (right or {}).get(field)
            comparable = left is not None and right is not None
            rows.append({"kind": field, "program": key, "before": before, "after": after,
                         "changed": comparable and canonical(before) != canonical(after),
                         "inventory_changed": not comparable,
                         "comparable": comparable})
    for field in ("targets", "raw_notices", "settled_notices"):
        for key in sorted(a[field].keys() | b[field].keys()):
            before, after = a[field].get(key), b[field].get(key)
            rows.append({"kind": field, "key": key, "before": before, "after": after,
                         "changed": canonical(before) != canonical(after), "comparable": True})
    return {"rows": rows, "any_flip": any(r["changed"] for r in rows),
            "inventory_changes": sorted({r["program"] for r in rows if r.get("inventory_changed")}),
            "counts": {kind: sum(r["changed"] for r in rows if r["kind"] == kind)
                       for kind in sorted({r["kind"] for r in rows})},
            "denominators": {kind: sum(r["comparable"] for r in rows if r["kind"] == kind)
                             for kind in sorted({r["kind"] for r in rows})}}


def input_drift(a, b):
    """C4 eligibility on captured exogenous inputs, not solver-derived rules."""
    reasons, windows = [], []
    elapsed = b["now"] - a["now"]
    if not 0 <= elapsed <= 1200:
        reasons.append("Elapsed time is outside zero to twenty minutes")
    wa = {w["id"]: w for w in a["windows"]}
    wb = {w["id"]: w for w in b["windows"]}
    if wa.keys() != wb.keys():
        reasons.append("The native window inventory changed")
    for wid in sorted(wa.keys() & wb.keys()):
        left, right = wa[wid], wb[wid]
        categorical = ("limit", "resets_at", "account", "kind", "scope", "unit", "enabled",
                       "rolling", "opens_at_first_use", "stale", "unavailable",
                       "reserve_per_day", "calls", "in_flight_p90")
        changed = [name for name in categorical if left.get(name) != right.get(name)]
        if changed:
            reasons.append(f"{wid}: native allowance or availability changed")
        delta = None
        if number(left.get("used")) and number(right.get("used")) and number(left.get("limit")):
            if left["limit"] > 0:
                delta = (right["used"] - left["used"]) / left["limit"] * 100
                if abs(delta) > .5 + 1e-9:
                    reasons.append(f"{wid}: meter movement exceeds half a percentage point")
        elif left.get("used") != right.get("used"):
            reasons.append(f"{wid}: a meter became measured or unmeasured")
        windows.append({"window": wid, "percentage_point_delta": delta,
                        "changed_allowance_fields": changed})
    pa = {p["key"]: p for p in a["programs"]}
    pb = {p["key"]: p for p in b["programs"]}
    if pa.keys() != pb.keys():
        reasons.append("The program inventory changed")
    spend = []
    for key in sorted(pa.keys() & pb.keys()):
        left, right = pa[key], pb[key]
        for field in ("ladders", "role_overrides", "queue_place", "class", "care", "hold",
                      "hold_lines", "max_lines", "current", "state", "cap", "audit_levels",
                      "audit_level_fixed", "pinned_until", "pinned_allocation", "demand"):
            if canonical(left.get(field)) != canonical(right.get(field)):
                reasons.append(f"{key}: {field} changed")
        for field in ("prices", "options", "speed", "overhead_seat_hours_per_hour"):
            if not small_coefficient_drift(left.get(field), right.get(field)):
                reasons.append(f"{key}: {field} changed by more than one percent or changed shape")
        sa, sb = left.get("measured_spend") or {}, right.get("measured_spend") or {}
        for wid in sorted(sa.keys() | sb.keys()):
            x, y = sa.get(wid, 0), sb.get(wid, 0)
            if number(x) and number(y):
                relative = abs(y - x) / abs(x) if x else (0 if not y else None)
                if relative is None or relative > .01 + 1e-9:
                    reasons.append(f"{key}: observed spend changed by more than one percent")
                spend.append({"program": key, "window": wid, "before": x, "after": y,
                              "relative_change": relative})
    return {"eligible": not reasons, "reasons": sorted(set(reasons)),
            "elapsed_seconds": elapsed, "meters": windows, "spend": spend}


def small_coefficient_drift(a, b):
    """One-percent numeric drift; provenance prose does not change a coefficient."""
    if number(a) and number(b):
        return abs(a - b) <= .01 * abs(a) + 1e-12
    if isinstance(a, dict) and isinstance(b, dict):
        ignored = {"basis", "fallback", "notes"}
        ka, kb = set(a) - ignored, set(b) - ignored
        return ka == kb and all(small_coefficient_drift(a[k], b[k]) for k in ka)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(small_coefficient_drift(x, y) for x, y in zip(a, b))
    return a == b


def pause_counts(problem, allocation):
    programs = {p["key"]: p for p in problem["programs"]}
    paused, eligible, critical, excluded = [], [], [], []
    for row in allocation.get("programs", []):
        p = programs.get(row["key"])
        if p is None or row.get("lines", 0) > 0 or row.get("state") not in {"paused", "waiting"}:
            continue
        wait = row.get("wait") or {}
        reason = None
        if p.get("hold") or p.get("hold_lines") == 0:
            reason = "Dan holds this program"
        elif p.get("state") == "halted":
            reason = "The program is halted"
        elif p.get("state") not in {"running", "paused"}:
            reason = "This is an unstarted queue place"
        elif (p.get("rule") or {}).get("pause") == "cap" or wait.get("reason") == "cap":
            reason = "Dan's declared program cap has been reached"
        elif wait.get("reason") == "patience" or wait.get("kind") == "patience":
            reason = "The answer names a patience wait"
        item = {"key": row["key"], "words": row.get("words"), "wait": wait,
                "why": row.get("why"), "class": p.get("class")}
        # C3 counts the event even when a declared cap or a patience choice
        # explains it. C2 excludes those reasons from false-pause candidates.
        running_wait = (p.get("state") in {"running", "paused"} and
                        not p.get("hold") and p.get("hold_lines") != 0)
        if running_wait:
            paused.append(item)
            if p.get("class") == "critical":
                critical.append(item)
        if reason:
            excluded.append({**item, "excluded_because": reason})
        else:
            eligible.append(item)
    return {"paused": paused, "eligible_fundable_probes": eligible,
            "critical": critical, "excluded": excluded,
            "mass_pause": len(paused) >= 2, "critical_pause": bool(critical)}


def boundary_facts(problem, record):
    return {
        "period_end": (problem.get("periods") or [{}])[0].get("end"),
        "stale_windows": sorted(w["id"] for w in problem["windows"]
                                if w.get("stale") or w.get("basis") == "stale" or
                                number(w.get("resets_at")) and w["resets_at"] <= problem["now"]),
        "rules": {p["key"]: {name: copy.deepcopy((p.get("rule") or {}).get(name))
                             for name in ("pause", "hard", "watch", "closed_routes", "lines")}
                  for p in problem["programs"]},
        "stands": {pool: {k: v.get(k) for k in ("held", "forced", "selected", "until")}
                   for pool, v in (problem.get("login_stability") or {}).items()},
        "notice_pending": copy.deepcopy(record.get("manager_notice_pending") or {}),
    }


def boundary_difference(a, b):
    """Candidates are labelled; these facts alone do not prove a flip justified."""
    return [field for field in sorted(a.keys() | b.keys())
            if canonical(a.get(field)) != canonical(b.get(field))]


def reversals(records):
    rows = []
    for first, middle, last in zip(records, records[1:], records[2:]):
        a, b, c = (decisions(item["record"]) for item in (first, middle, last))
        for kind in ("targets", "raw_notices", "settled_notices"):
            for key in sorted(a[kind].keys() | b[kind].keys() | c[kind].keys()):
                x, y, z = a[kind].get(key), b[kind].get(key), c[kind].get(key)
                if canonical(x) == canonical(z) and canonical(x) != canonical(y):
                    rows.append({"kind": kind, "key": key,
                                 "looks": [r["tag"] for r in (first, middle, last)],
                                 "before": x, "middle": y, "after": z,
                                 "low_drift": (input_drift(first["input_problem"], middle["input_problem"])["eligible"]
                                               and input_drift(middle["input_problem"], last["input_problem"])["eligible"])})
    return rows
