"""Independent spend and physical-limit arithmetic promoted from hv_check.py.

Source: [ap:WB7NHT], tools/hv_check.py, nested_p90, scope_ok, spend_tables,
overlap and checks A/B/C/D/E. No solver matrix row is read. Unlike that older
checker, a multi-account ChatGPT fleet is NOT paced per physical account; its
physical 95% bound is checked instead. Funding buckets remain a named coverage
gap. Native policy helpers are used only for external standing residue and
model-family identity, as the original checker's optional B2 leg did.
"""
from __future__ import annotations

import math

from .frozen import number

Z = 1.28
DATED = {"weekly", "monthly", "daily", "period", "cash_day"}


def dated(w):
    return (number(w.get("resets_at")) and w.get("kind") in DATED and
            not w.get("opens_at_first_use") and not w.get("rolling"))


def stale(w, now):
    return (w.get("basis") == "stale" or w.get("stale") is True or
            number(w.get("resets_at")) and w["resets_at"] <= now)


def scope_ok(w, seat):
    scope = str(w.get("scope", "account"))
    model = scope.partition(":")[2] if scope.startswith("model:") else w.get("model")
    if not model:
        return True
    model = str(model).casefold().replace(" ", "-").replace(".", "-")
    model = {"fable": "claude-fable-5-2", "fable-5-2": "claude-fable-5-2"}.get(model, model)
    return model == str(seat or "").partition("@")[0].rsplit("/", 1)[-1].casefold()


def nested_p90(mean, atoms_by_program):
    within = []
    for sds in atoms_by_program.values():
        sds = [max(0.0, s) for s in sds]
        within.append(math.sqrt(.5 * sum(s * s for s in sds) + .5 * sum(sds) ** 2))
    fleet = math.sqrt(.75 * sum(s * s for s in within) + .25 * sum(within) ** 2)
    return mean + Z * fleet


def ladder_of(program, block):
    if block.startswith("role:"):
        definition = program["role_overrides"][block[5:]]
        return definition["ladder"], definition
    return block, program["ladders"][block]


def _seat_account(key):
    """Split one published seat-hours key: a typed ``(seat, account)`` pair or the legacy ``seat|account`` text."""
    if isinstance(key, tuple):
        seat, account = (key[0], key[1]) if len(key) > 1 else (key[0], "")
        return str(seat), str(account)
    seat, _, account = str(key).rpartition("|")
    return seat, account


def _price_cells(prices, seat, ladder):
    """One seat's priced windows: the typed ``(seat, ladder)`` key first, then the pre-P5 text key."""
    return prices.get((seat, ladder)) or prices.get(f"{seat}|{ladder}") or {}


def spend_tables(problem, answer):
    by_account = {}
    for w in problem["windows"]:
        by_account.setdefault(w["account"], []).append(w)
    programs = {p["key"]: p for p in problem["programs"]}
    periods = []
    mean, atoms, unknown = {}, {}, set()
    for key, forecast in (answer.get("solver") or {}).get("forecasts", {}).items():
        if not forecast:
            continue
        p = programs[key]
        if len(forecast) > len(periods):
            periods = [(f["start"], f["end"]) for f in forecast]
        for t, f in enumerate(forecast):
            for block, cells in f["seat_hours"].items():
                ladder, _ = ladder_of(p, block)
                for seat_account, hours in cells.items():
                    if hours <= 0:
                        continue
                    seat, account = _seat_account(seat_account)
                    price = _price_cells(p.get("prices", {}), seat, ladder)
                    for w in by_account.get(account, []):
                        if not scope_ok(w, seat):
                            continue
                        cell = price.get(w["id"])
                        if cell is None or not number(cell.get("mean")):
                            unknown.add((key, w["id"], block, seat))
                            continue
                        mu = cell["mean"]
                        high = cell.get("p90") if number(cell.get("p90")) else mu
                        k = key, w["id"], t
                        mean[k] = mean.get(k, 0.0) + hours * mu
                        if high > mu:
                            a = atoms.setdefault(k, {})
                            atom = block, seat, account
                            a[atom] = a.get(atom, 0.0) + hours * (high - mu) / Z
    return periods, mean, atoms, unknown


def overlap(a, b, start, end):
    return max(0.0, min(b, end) - max(a, start)) / (end - start) if end > start else 0.0


def check_answer(problem, answer, plan=None):
    out = {"status": "unchecked", "violations": [], "checks": [], "coverage_gaps": [],
           "basis": "Independent arithmetic from published seat-hours, price cells and native windows"}
    if not (answer.get("solver") or {}).get("forecasts"):
        out["coverage_gaps"].append("No native seat-hour forecast was published")
        return out
    periods, means, atoms, unknown = spend_tables(problem, answer)
    if not periods:
        out["coverage_gaps"].append("All published forecasts are empty")
        return out
    out["status"] = "checked"
    if unknown:
        out["coverage_gaps"].append({"unpriced_positive_work": [list(x) for x in sorted(unknown)]})
    previews = [p["key"] for p in problem["programs"] if p.get("preview_only")]
    if previews:
        out["coverage_gaps"].append({"standing_previews_not_independently_reconstructed": previews})
    cfg, now = problem["language"]["defaults"], problem["now"]
    keys = [p["key"] for p in problem["programs"]]
    end_all = periods[-1][1]
    fleet = len({w["account"] for w in problem["windows"] if w.get("pool") == "chatgpt"}) > 1
    if fleet:
        out["coverage_gaps"].append(
            "Reset-local ChatGPT funding, per-program fleet buckets and Extras provenance are not independently certified")
    out["coverage_gaps"].append("Per-program ordinary buckets and Extras grants are not physical-limit checks")

    def total(wid, a, b, key=None):
        return sum(means.get((k, wid, t), 0.0) * overlap(a, b, s, e)
                   for k in (keys if key is None else [key]) for t, (s, e) in enumerate(periods))

    def p90(wid, a, b):
        per = {}
        for k in keys:
            combined = {}
            for t, (s, e) in enumerate(periods):
                fraction = overlap(a, b, s, e)
                for atom, sd in atoms.get((k, wid, t), {}).items():
                    combined[atom] = combined.get(atom, 0.0) + sd * fraction
            if combined:
                per[k] = list(combined.values())
        return nested_p90(total(wid, a, b), per)

    def bound(kind, value, allowed, **facts):
        tolerance = 1e-6 * max(1.0, abs(allowed))
        row = {"check": kind, "value": value, "allowed": allowed,
               "tolerance": tolerance, **facts}
        out["checks"].append(row)
        if value > allowed + tolerance:
            out["violations"].append(row)

    for w in problem["windows"]:
        wid = w["id"]
        if stale(w, now) or not number(w.get("limit")) or not number(w.get("used")):
            continue
        limit, used, width = w["limit"], w["used"], w.get("seconds")
        is_fleet = (fleet and w.get("pool") == "chatgpt" and dated(w)
                    and w.get("scope", "account") == "account")
        if dated(w):
            segments = [(now, w["resets_at"], True)]
            at = w["resets_at"]
            while number(width) and width > 0 and at < end_all:
                segments.append((at, at + width, False))
                at += width
            for begin, finish, initial in segments:
                if begin >= end_all:
                    break
                reserve = float(w.get("reserve_per_day") or 0) * (finish - begin) / 86400
                available = max(0.0, cfg["aim"] * limit - (used if initial else 0) - reserve)
                stops = sorted({min(finish, end_all),
                                *(e for _, e in periods if begin < e < min(finish, end_all))})
                for stop in stops:
                    spent = total(wid, begin, stop)
                    if spent <= 0:
                        continue
                    room = available * (stop - begin) / (finish - begin)
                    if not is_fleet:
                        bound("paced mean", spent, room, window=wid, at=stop, unit=w["unit"])
                    else:
                        physical = max(0.0, available - (float(w.get("in_flight_p90") or 0) if initial else 0))
                        bound("ChatGPT physical p90" if stop <= periods[0][1] else "ChatGPT physical mean",
                              p90(wid, begin, stop) if stop <= periods[0][1] else spent,
                              physical, window=wid, at=stop, unit=w["unit"])
                    if initial and stop <= periods[0][1] + 1e-6:
                        external = plan._external_commitments(problem, w) if plan else 0
                        residue = 0.0
                        if is_fleet and plan:
                            # Existing helper only for the residual input term,
                            # never for either the new-work spend or its limit.
                            from oc_allocator_loop import FillRoom
                            selected = any((r.get("logins") or {}).get("chatgpt") ==
                                           w["account"].split(":", 1)[-1]
                                           and r.get("lines", 0) > 0 for r in answer["programs"])
                            if selected:
                                residue = FillRoom(problem, chatgpt_account=w["account"]).external_committed.get(wid, 0)
                            if residue:
                                bound("ChatGPT physical p90 with standing residue",
                                      p90(wid, begin, stop) + residue,
                                      max(0.0, available - float(w.get("in_flight_p90") or 0)),
                                      window=wid, at=stop, unit=w["unit"], residue=residue)
                        allowed = max(0.0, cfg["hard_cap"] * limit - used - reserve -
                                      float(w.get("in_flight_p90") or 0) - external)
                        bound("hard p90", p90(wid, begin, stop) + residue, allowed,
                              window=wid, at=stop, unit=w["unit"], external=external)
        elif number(width) and width > 0 and not w.get("opens_at_first_use"):
            meter_at = w.get("meter_at") if number(w.get("meter_at")) else now
            calls = [c for c in w.get("calls", []) if not c.get("estimated") or c["at"] > meter_at]
            known = sum(c["amount"] for c in calls if c["at"] <= meter_at)
            residual = max(0.0, used - known)
            near = now + 12 * 3600
            cuts = {now, end_all, near}
            for s, e in periods:
                cuts.update((s, e, s + width, e + width))
            for c in w.get("calls", []):
                cuts.update((c["at"], c["at"] + width))
            for at in sorted(c for c in cuts if now <= c <= end_all + width):
                spent = total(wid, at - width, at)
                if spent <= 0:
                    continue
                existing = residual * max(0.0, 1 - (at - now) / width) + sum(
                    c["amount"] for c in calls if at - width < c["at"] <= at)
                allowed = max(0.0, limit - existing - float(w.get("in_flight_p90") or 0))
                bound("rolling p90" if at <= near else "rolling mean",
                      p90(wid, at - width, at) if at <= near else spent, allowed,
                      window=wid, at=at, unit=w["unit"])
        elif number(width) and width > 0:
            reset = w.get("resets_at")
            if reset is not None and reset <= now:
                reset = None
            if reset is None and used == 0:
                reset = now + width
            near = now + 12 * 3600
            cuts = {now, end_all, *(e for _, e in periods), *(s for s, _ in periods)}
            if now < near < end_all:
                cuts.add(near)
            if reset is not None:
                at = reset
                while at < end_all:
                    if at > now:
                        cuts.add(at)
                    at += width
            for at in sorted(c for c in cuts if now < c <= end_all):
                initial = reset is None or at <= reset
                start = now if initial else reset + math.floor((at - reset - 1e-6) / width) * width
                spent = total(wid, start, at)
                if spent <= 0:
                    continue
                allowed = max(0.0, limit - ((used + float(w.get("in_flight_p90") or 0)) if initial else 0))
                bound("first-use p90" if at <= near else "first-use mean",
                      p90(wid, start, at) if at <= near else spent, allowed,
                      window=wid, at=at, unit=w["unit"])
    check_programs(problem, answer, periods, out, bound)
    return out


def check_programs(problem, answer, periods, out, bound):
    """Retain hv_check's permission/work checks; count role-local cap increases."""
    try:
        from oc_allocator import model_family
    except ImportError:
        model_family = lambda name: name.partition("-")[0]
    rows = {r["key"]: r for r in answer["programs"]}
    cap_increases, base_cap = {}, {}
    for p in problem["programs"]:
        key = p["key"]
        row = rows.get(key)
        if row is None:
            out["violations"].append({"check": "missing program row", "program": key})
            continue
        forecast = (answer.get("solver") or {}).get("forecasts", {}).get(key, [])
        backlog = p.get("backlog_line_hours")
        if number(backlog):
            bound("finite accepted work", sum(f.get("accepted_work", 0) for f in forecast),
                  backlog, program=key)
        bound("line cap", row.get("lines", 0), p.get("max_lines", 0), program=key)
        makers = {model_family(s["seat"].partition("@")[0]) for s in
                  (row.get("seats") or {}).get("implementers", [])}
        blocks = [(name, choices) for name, choices in (row.get("seats") or {}).items()]
        blocks += [("role:" + name, choices) for name, choices in (row.get("role_seats") or {}).items()]
        for block, choices in blocks:
            ladder, definition = ladder_of(p, block)
            admitted = {s["seat"] for s in definition.get("seats", [])}
            for seat in choices if isinstance(choices, list) else [choices]:
                if seat["seat"] not in admitted:
                    out["violations"].append({"check": "seat admission", "program": key,
                                              "block": block, "seat": seat["seat"]})
                if ladder in problem.get("rules", {}).get("deciding_ladders", []) and (
                        model_family(seat["seat"].partition("@")[0]) in makers):
                    out["violations"].append({"check": "deciding family", "program": key,
                                              "block": block, "seat": seat["seat"]})
        chosen_cap = {}
        for t, f in enumerate(forecast):
            duration = (f["end"] - f["start"]) / 3600
            bound("primary work capacity", f.get("primary_hours", 0),
                  (row.get("lines", 0) if t == 0 else p["max_lines"]) * duration,
                  program=key, period=t)
            for block, cells in f["seat_hours"].items():
                ladder, definition = ladder_of(p, block)
                admitted = {s["seat"]: s for s in definition.get("seats", [])}
                pools = {}
                for route, hours in cells.items():
                    if hours <= 1e-10:
                        continue
                    seat, account = _seat_account(route)
                    pool = account.split(":", 1)[0]
                    if seat not in admitted:
                        out["violations"].append({"check": "forecast seat admission", "program": key,
                                                  "period": t, "block": block, "seat": seat})
                    else:
                        permitted = {r.get("pool") for r in admitted[seat].get("routes", [])}
                        if permitted and not {pool, account} & permitted:
                            out["violations"].append({"check": "forecast route admission", "program": key,
                                                      "period": t, "seat": seat, "account": account})
                    if t == 0 and account in (p.get("rule") or {}).get("closed_routes", {}):
                        out["violations"].append({"check": "closed route", "program": key,
                                                  "block": block, "account": account, "hours": hours})
                    if t == 0 and pool in problem.get("seat_caps", {}):
                        pools.setdefault(pool, set()).add(seat)
                if t == 0:
                    for pool, seats in pools.items():
                        if ladder == "implementers":
                            # The row, not a fractional seat-hour cell, supplies
                            # whole concurrent primary line counts.
                            choices = (row.get("role_seats") or {}).get(block[5:], []) if block.startswith("role:") else (
                                (row.get("seats") or {}).get(ladder, []))
                            choices = choices if isinstance(choices, list) else [choices]
                            count = sum(s.get("lines", 1) for s in choices if s["seat"] in seats)
                        else:
                            count = len(seats)
                        chosen_cap.setdefault(block, {})[pool] = count
        for block, pools in (p.get("seat_cap_standing") or {}).items():
            for pool, count in pools.items():
                base_cap[pool] = base_cap.get(pool, 0) + count
        for block, pools in chosen_cap.items():
            for pool, count in pools.items():
                base = (p.get("seat_cap_standing") or {}).get(block, {}).get(pool, 0)
                cap_increases[pool] = cap_increases.get(pool, 0) + max(0, count - base)
    for pool, limit in problem.get("seat_caps", {}).items():
        bound("new concurrent seats", cap_increases.get(pool, 0), max(0, limit - base_cap.get(pool, 0)),
              pool=pool, standing=base_cap.get(pool, 0),
              unrelated_occupied=problem.get("seat_cap_occupied", {}).get(pool, 0))
