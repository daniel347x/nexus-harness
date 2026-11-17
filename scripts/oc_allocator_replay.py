"""Frozen regression replays, not the allocator's operational policy.

Ports replay.py (pace-buckets-UUHIBX), replay_buckets.py (allocator-math-ZWZOY2)
and cast_replay.py (seat-allocator-F6IHSX). The random draws, iteration order and
state arithmetic remain the references'. Work accounting is observational.
Historical constants apply only to reproduction; today's aim is provider data.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import random
import re
import statistics

FIXTURES = Path(__file__).parent / "fixtures" / "allocator" / "replay"
HISTORICAL_CAST = FIXTURES / "historical" / "historical_cast_2026.json"
R, HORIZON, SIGMA, HALT_HOUR = 168, 6, .6, 360
LEVELS = (0., .25, .5, .75, 1.)
GROUPS = {"anthropic": "claude", "openai": "chatgpt"}
SURV = [(0, 1.), (1, .93), (3, .87), (6, .81), (12, .76), (24, .69),
        (48, .64), (72, .64), (120, .48), (168, .45)]


def survival(k):
    if k >= SURV[-1][0]:
        return SURV[-1][1]
    for (k0, s0), (k1, s1) in zip(SURV, SURV[1:]):
        if k0 <= k <= k1:
            return s0 + (s1 - s0) * (k - k0) / (k1 - k0)
    return 1.


SURV_CUM = [0.]
for _k in range(400):
    SURV_CUM.append(SURV_CUM[-1] + survival(_k + .5))


def _json(path):
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def load(path):
    rows = _json(path)
    hr0 = min(r["hr"] for r in rows)
    n = max(r["hr"] for r in rows) - hr0 + 1
    baseline = {g: [0.] * n for g in GROUPS.values()}
    programs = {g: defaultdict(lambda: [0.] * n) for g in GROUPS.values()}
    for row in rows:
        group, hour = GROUPS[row["provider"]], row["hr"] - hr0
        if row["prog"] == "_outside":
            baseline[group][hour] += row["usd"]
        else:
            programs[group][row["prog"]][hour] += row["usd"]
    return n, baseline, {g: dict(v) for g, v in programs.items()}


def lifecycle(trace):
    active = [h for h, value in enumerate(trace) if value > 0]
    return (active[0], active[-1]) if active else (None, None)


class Window:
    """The reference's scaled week, queue and five-cycle deep queue."""

    def __init__(self, n, baseline, programs, start, m, queue_min_share=.02):
        self.start = start
        total = sum(sum(t) for t in programs.values())
        span = range(start, start + R)
        self.inside = {p: t for p, t in programs.items() if any(t[h] > 0 for h in span)}
        unthrottled = sum(baseline[h] for h in span) + sum(t[h] for t in self.inside.values() for h in span)
        self.f = m * 100. / unthrottled
        self.base = [baseline[h] * self.f for h in span]
        self.base_hist = [baseline[h] * self.f for h in range(max(0, start - 24), start)] or self.base[:24]
        self.prog_traces = {p: [t[h] * self.f for h in span] for p, t in self.inside.items()}
        self.prog_hist = [sum(t[h] for t in self.inside.values()) * self.f
                          for h in range(max(0, start - 24), start)]
        candidates = []
        for p, trace in programs.items():
            if p in self.inside or sum(trace) < queue_min_share * total:
                continue
            a, b = lifecycle(trace)
            candidates.append((p, a, b, [v * self.f for v in trace[a:b + 1]]))
        after = sorted((c for c in candidates if c[1] >= start + R), key=lambda c: c[1])
        before = sorted((c for c in candidates if c[2] < start), key=lambda c: -c[2])
        self.queue = [(p, trace) for p, a, b, trace in after + before]
        every = []
        for p, trace in programs.items():
            if sum(trace) < queue_min_share * total:
                continue
            a, b = lifecycle(trace)
            every.append((a, p, [v * self.f for v in trace[a:b + 1]]))
        every.sort()
        k = next((i for i, entry in enumerate(every) if entry[0] >= start), 0)
        ring = every[k:] + every[:k]
        self.deep_queue = [(p, trace) for _ in range(5) for a, p, trace in ring]


def _remaining(trace, position):
    k = max(0, int(position))
    return (sum(trace[k + 1:]) + trace[k] * (1 - (position - k))) if k < len(trace) else 0.


def base_simulate(win, cfg, seed, *, stretch=False, aim=87.5, hard=95.):
    """replay.py's exact decisions; added counters never feed back into them."""
    kind, weight = cfg["kind"], cfg.get("w", .5)
    use_surv, use_queue = cfg.get("surv", True), cfg.get("queue", False)
    rng_seed = seed * 100003 + win.start
    traces = [list(t) for t in win.prog_traces.values()]
    pos, started_at = [0.] * len(traces), [0] * len(traces)
    queue = (list(win.deep_queue) if use_queue == "deep" else list(win.queue)) if use_queue else []
    used = prog_spent = 0.
    theta, pending = 1., None
    looks = changes = dry = starts = next_look = last_look = 0
    fc_since = act_since = 0.
    plan = [0.] * HORIZON
    base_total_est = (sum(win.base_hist) / len(win.base_hist)) * R if win.base_hist else 0.
    fixed_rate = max(0., (aim - base_total_est) / R)
    recent_prog = list(win.prog_hist[-24:])
    deferred = discarded = 0.

    def demand_at(i, h):
        k = int(pos[i]) if stretch else h - started_at[i]
        return traces[i][k] if 0 <= k < len(traces[i]) else 0.

    def future_demand(h0, hours):
        out = []
        for d in range(hours):
            h, total = h0 + d, 0.
            for i, trace in enumerate(traces):
                k = int(pos[i]) + d if stretch else h - started_at[i]
                if 0 <= k < len(trace):
                    total += trace[k]
            out.append(total)
        return out

    capped = False
    for h in range(R):
        if h == next_look or (h > last_look and fc_since > 0 and h - last_look >= 1 and
                              (act_since > 2 * fc_since or act_since < .4 * fc_since)):
            looks += 1
            last_look = h
            hz = min(HORIZON, R - h)
            eps = math.exp(random.Random(rng_seed * 1000 + h).gauss(0., SIGMA))
            plan = [v * eps for v in future_demand(h, hz)]
            plan_h = sum(plan)
            plan_rate = plan_h / hz if hz else 0.
            base_rate = (sum(win.base[max(0, h - 24):h]) / min(24, h)) if h >= 6 else (
                sum(win.base_hist) / len(win.base_hist) if win.base_hist else 0.)
            base_rest = base_rate * (R - h)
            rec = recent_prog[-24:]
            recent_rate = sum(rec) / len(rec) if rec else plan_rate
            left = R - h
            surv_hours = SURV_CUM[left] - SURV_CUM[hz] if use_surv else max(0, left - hz)
            best, capped = None, True
            for level in LEVELS:
                cap = used + base_rest * 1.25 + level * plan_h * 2. + level * plan_rate * .7
                if cap > hard and level > 0:
                    continue
                if level > 0:
                    capped = False
                effective = ("pace_line" if queue else "fable") if kind == "hybrid" else kind
                if effective == "fable":
                    planned = used + base_rest + level * plan_h + weight * level * recent_rate * surv_hours
                    x = planned - aim
                    loss = -x if x < 0 else 2 * x
                elif effective == "pace_line":
                    x = used + base_rest + level * plan_rate * left - aim
                    loss = -x if x < 0 else 2 * x
                elif kind == "pace_fixed":
                    x = level * plan_rate - fixed_rate
                    loss = -x if x < 0 else 2 * x
                elif kind == "pace_cum":
                    line_next = (aim - base_total_est) * min(R, h + hz) / R
                    over = prog_spent + level * plan_h - line_next
                    loss = (0. if over <= 0 else 1000 + over) - level * 1e-6
                elif kind == "none":
                    loss = -level
                else:
                    raise ValueError(kind)
                if best is None or loss < best[0] - 1e-12 or (abs(loss - best[0]) <= 1e-12 and level > best[1]):
                    best = (loss, level)
            new_theta = 1. if kind == "none" else best[1] if best else 0.
            if new_theta != (pending[1] if pending else theta):
                changes += 1
                pending = (h + 1, new_theta)
            if queue:
                line_rate = max(0., (aim - used - base_rest) / left) if left else 0.
                expect = plan_rate
                for _ in range(cfg.get("qmax", 1)):
                    if not queue or expect >= cfg.get("qthresh", .8) * line_rate:
                        break
                    p, trace = queue.pop(0)
                    traces.append(list(trace))
                    started_at.append(h + 1)
                    pos.append(-1. if stretch else 0.)
                    starts += 1
                    expect += sum(trace[:24]) / 24.
            next_look = h + HORIZON
            fc_since = act_since = 0.
        if pending and pending[0] <= h:
            theta, pending = pending[1], None
        dem = sum(demand_at(i, h) for i in range(len(traces)) if stretch or h >= started_at[i])
        recent_prog.append(dem)
        prog = theta * dem
        planned_prog = prog
        late = sum(theta * demand_at(i, h) for i in range(len(traces))
                   if stretch and pos[i] >= 0 and int(pos[i]) < h - started_at[i])
        spend, refused = win.base[h] + prog, 0.
        if used + spend > hard:
            refused = used + spend - hard
            spend = max(0., hard - used)
            prog = max(0., spend - win.base[h])
        deferred += late * (prog / planned_prog if planned_prog else 0.)
        discarded += max(0., (planned_prog if stretch else dem) - prog)
        if (refused > .05 or (capped and dem > .05 and theta == 0.)) and R - h > 6:
            dry += 1
        used += spend
        prog_spent += prog
        if stretch:
            for i in range(len(traces)):
                pos[i] += 1. if pos[i] < 0 else theta
        fc_since += win.base[h] + theta * (plan[min(h - last_look, len(plan) - 1)] if plan else 0.)
        act_since += spend
    unfinished = sum(_remaining(t, pos[i]) for i, t in enumerate(traces)) if stretch else 0.
    return {"landing": used, "dry": dry, "looks": looks, "changes": changes, "starts": starts,
            "work": prog_spent, "deferred": deferred, "discarded": discarded, "unfinished": unfinished,
            "lost": discarded + unfinished}


BASE_CONFIGS = {
    "none": {"kind": "none"}, "fable_w1": {"kind": "fable", "w": 1.},
    "fable_w0.5": {"kind": "fable", "w": .5}, "fable_w0.25": {"kind": "fable", "w": .25},
    "fable_w0": {"kind": "fable", "w": 0.}, "pace_line": {"kind": "pace_line"},
    "pace_fixed": {"kind": "pace_fixed"}, "pace_cum": {"kind": "pace_cum"},
}
for _kind in ("fable_w0.5", "fable_w1", "pace_line", "pace_cum", "pace_fixed", "hybrid"):
    for _suffix, _queue, _threshold, _max in (("+Q", True, .8, 1), ("+QQ", True, 1., 3),
                                              ("+Qd", "deep", 1., 3)):
        BASE_CONFIGS[_kind + _suffix] = {
            **BASE_CONFIGS.get(_kind, {"kind": "hybrid", "w": .5}),
            "queue": _queue, "qthresh": _threshold, "qmax": _max}

BUCKET_CONFIGS = {
    "shares as reservations, band 2h": {"band": 2., "elastic": True, "admission": "reserved"},
    "buckets, no band": {"band": 0., "elastic": False},
    "buckets, band 2h": {"band": 2., "elastic": False},
    "buckets + elastic, no band": {"band": 0., "elastic": True},
    "buckets + elastic, band 2h": {"band": 2., "elastic": True},
    "buckets + elastic, band 4h": {"band": 4., "elastic": True},
    "+ deep queue, band 2h": {"band": 2., "elastic": True, "queue": "deep"},
    "+ deep queue, band 4h": {"band": 4., "elastic": True, "queue": "deep"},
    "+ deep queue, no elastic, band 2h": {"band": 2., "elastic": False, "queue": "deep"},
    "band 2h, evict at 1.5x": {"band": 2., "elastic": True, "tol": 1.5},
    "band 2h, pool relay 3h": {"band": 2., "elastic": True, "pool_band": 3.},
    "band 2h, pool relay 6h": {"band": 2., "elastic": True, "pool_band": 6.},
    "band 4h, pool relay 6h, deep queue": {"band": 4., "elastic": True, "pool_band": 6., "queue": "deep"},
}
REPRODUCTION_ROWS = ("shares as reservations, band 2h", "buckets + elastic, band 2h",
                     "band 2h, pool relay 3h")


def down(x):
    return max(q for q in LEVELS if q <= x + 1e-9)


def bucket_simulate(win, cfg, seed, *, hard=95.):
    """The original per-program buckets, relay and random draw order."""
    aim, band = cfg.get("aim", 85.), cfg.get("band", 2.)
    elastic, depth_h = cfg.get("elastic", True), cfg.get("depth", 24.)
    rng_seed = seed * 100003 + win.start
    base_rate0 = sum(win.base_hist) / len(win.base_hist) if win.base_hist else 0.
    line0 = max(1e-9, (aim - base_rate0 * R) / R)
    programs = []
    shares = (.25, 1 / 3, .5, 1.)
    for name, trace in win.prog_traces.items():
        active = [h for h, v in enumerate(trace) if v > 0]
        if not active:
            continue
        a, b = active[0], active[-1]
        body = trace[a:b + 1]
        busy = [v for v in body if v > 0]
        need = (sum(busy) / len(busy)) / line0
        share = next((s for s in shares if s >= need), 1.)
        programs.append({"name": name, "trace": body, "arrive": a, "share": share})
    programs.sort(key=lambda p: p["arrive"])
    if cfg.get("queue") == "deep":
        for name, trace in win.deep_queue[:40]:
            busy = [v for v in trace if v > 0]
            if not busy:
                continue
            need = (sum(busy) / len(busy)) / line0
            programs.append({"name": name + "+q", "trace": list(trace), "arrive": 0,
                             "share": next((s for s in shares if s >= need), 1.), "extra": True})
    for rank, p in enumerate(programs):
        p.update(rank=rank, pos=0., state="queued", theta=0., credit=0., quiet=0, want=0., eps=1., lift=0.)
    used = ahead = work = deferred = discarded = 0.
    dry = changes = starts = waits = 0
    for h in range(R):
        left = R - h
        base_rate = (sum(win.base[max(0, h - 24):h]) / min(24, h)) if h >= 6 else base_rate0
        base_rest = base_rate * left
        line = max(0., (aim - used - base_rest) / left)
        if cfg.get("admission") == "reserved":
            active_share = sum(p["share"] for p in programs if p["state"] == "running" and p["quiet"] < 2)
            for p in programs:
                if p["state"] == "queued" and p["arrive"] <= h and active_share + p["share"] <= 1. + 1e-9:
                    p["state"] = "running"
                    p["credit"], p["new"] = 0., True
                    active_share += p["share"]
                    starts += 1
        running = [p for p in programs if p["state"] == "running"]
        for p in running:
            if h % HORIZON == p["rank"] % HORIZON or p.get("new"):
                p["eps"] = math.exp(random.Random(rng_seed * 1000 + h * 131 + p["rank"]).gauss(0., SIGMA))
            k = int(p["pos"])
            nxt = [v for v in p["trace"][k:k + HORIZON]]
            p["want"] = (sum(nxt) / max(1, len(nxt))) * p["eps"]
        for p in running:
            pace, old = p["share"] * line, p["theta"]
            if p.pop("new", False):
                p["theta"] = 1. if p["want"] <= 1e-9 else max(.25, down(min(1., pace / p["want"])))
                p["ref"] = 0.
            elif band <= 0:
                p["theta"] = 1. if p["want"] <= 1e-9 else max(.25, down(min(
                    1., (pace + max(p["credit"], 0.) / HORIZON) / p["want"])))
            elif p["credit"] - p.get("ref", 0.) < -band * pace and p["theta"] > .25:
                p["theta"] -= .25
                p["ref"] = p["credit"]
            elif p["credit"] - p.get("ref", 0.) > band * pace and p["theta"] < 1.:
                p["theta"] += .25
                p["ref"] = p["credit"]
            if old != p["theta"] and old > 0.:
                changes += 1
            p["lift"] = 0.
        expect = sum(p["theta"] * p["want"] for p in running)
        if cfg.get("admission") != "reserved":
            n_new = 0
            for p in programs:
                if expect >= line or n_new >= cfg.get("qmax", 3) or (cfg.get("pool_band") is not None and ahead > 0):
                    break
                if p["state"] == "queued" and p["arrive"] <= h:
                    k = int(p["pos"])
                    nxt = p["trace"][k:k + HORIZON]
                    p["eps"] = math.exp(random.Random(rng_seed * 1000 + h * 131 + p["rank"]).gauss(0., SIGMA))
                    p["want"] = (sum(nxt) / max(1, len(nxt))) * p["eps"]
                    pace = p["share"] * line
                    p["theta"] = 1. if p["want"] <= 1e-9 else max(.25, down(min(1., pace / p["want"])))
                    p.update(state="running", credit=0., lift=0., ref=0.)
                    running.append(p)
                    starts += 1
                    n_new += 1
                    expect += p["theta"] * p["want"]
            tol, pool_band = cfg.get("tol", 1.25), cfg.get("pool_band")
            for p in sorted(running, key=lambda p: -p["rank"]):
                if len(running) <= 1:
                    break
                if pool_band is None:
                    if expect <= line * tol:
                        break
                elif not (ahead > pool_band * line and expect > line):
                    break
                expect -= p["theta"] * p["want"]
                p.update(state="queued", theta=0., lift=0.)
                running.remove(p)
                waits += 1
                if pool_band is not None:
                    ahead = 0.
        waiting = any(p["state"] == "queued" and p["arrive"] <= h for p in programs)
        if elastic and expect < line and not waiting:
            for p in sorted(running, key=lambda p: p["rank"]):
                while p["theta"] + p["lift"] < 1. and p["want"] > 1e-9 and expect + .25 * p["want"] <= line:
                    p["lift"] += .25
                    expect += .25 * p["want"]
        hz, capped = min(HORIZON, left), False
        for _ in range(8):
            plan_rate = sum((p["theta"] + p["lift"]) * p["want"] for p in running)
            if used + base_rest * 1.25 + plan_rate * hz * 2. + plan_rate * .7 <= hard or plan_rate <= 1e-9:
                break
            capped = True
            for p in sorted(running, key=lambda p: -p["rank"]):
                if p["lift"] > 0:
                    p["lift"] -= .25
                    break
                if p["theta"] > 0:
                    p["theta"] -= .25
                    break
        spend_p = dem_all = late = 0.
        for p in running:
            k = int(p["pos"])
            d = p["trace"][k] if k < len(p["trace"]) else 0.
            dem_all += d
            th = min(1., p["theta"] + p["lift"])
            s = th * d
            if k < h - p["arrive"]:
                late += s
            p["spend"], p["charge"] = s, min(s, p["theta"] * d)
            spend_p += s
            p["quiet"] = p["quiet"] + 1 if d <= 1e-9 else 0
            p["pos"] += th if d > 1e-9 else 1.
            if p["pos"] >= len(p["trace"]):
                p["state"] = "done"
        spend, refused, planned = win.base[h] + spend_p, 0., spend_p
        if used + spend > hard:
            refused = used + spend - hard
            scale = max(0., hard - used - win.base[h]) / spend_p if spend_p > 0 else 0.
            spend_p *= scale
            spend = max(0., hard - used)
        deferred += late * (spend_p / planned if planned else 0.)
        discarded += max(0., planned - spend_p)
        if (refused > .05 or (capped and dem_all > .05 and
                              all(p["theta"] + p["lift"] <= 0 for p in running))) and left > 6:
            dry += 1
        used += spend
        work += spend_p
        ahead = max(-24. * line, min(24. * line, ahead + spend_p - line))
        for p in running:
            pace = p["share"] * line
            p["credit"] = max(-depth_h * pace, min(depth_h * pace, p["credit"] + pace - p.get("charge", 0.)))
    unfinished = sum(_remaining(p["trace"], p["pos"]) for p in programs)
    return {"landing": used, "dry": dry, "changes": changes / max(1, starts), "starts": starts,
            "waits": waits, "work": work, "deferred": deferred, "discarded": discarded,
            "unfinished": unfinished, "lost": discarded + unfinished,
            "programs": sum(1 for p in programs if p["state"] != "queued" or p["arrive"] < R and not p.get("extra"))}


def _mean(rows, key):
    return statistics.mean(r[key] for r in rows) if rows else None


def _summary(rows):
    if not rows:
        return {}
    values = [r["landing"] for r in rows]
    return {"landing": statistics.mean(values), "minimum": min(values), "maximum": max(values),
            "dry": _mean(rows, "dry"), "waits": _mean(rows, "waits") if "waits" in rows[0] else 0.,
            "max_waits": max(r.get("waits", 0) for r in rows),
            **{key: _mean(rows, key) for key in ("work", "deferred", "discarded", "unfinished", "lost")}}


# @beacon[
#   id=oc-allocator-replay@replay_grid,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Runs the frozen base or bucket model without changing draw order and retains every sample plus separate served-late discarded and unfinished work counters.,
# ]
def replay_grid(path, configs, *, model="buckets", seeds=3, m=1.3, stride=8, aim=None, hard=95., stretch=False):
    n, baseline, programs = load(path)
    starts = list(range(0, n - R + 1, stride))
    rows = []
    for group in GROUPS.values():
        windows = [Window(n, baseline[group], programs[group], start, m) for start in starts]
        for name, original in configs.items():
            cfg = dict(original)
            if aim is not None:
                cfg["aim"] = aim
            results = []
            for window in windows:
                for seed in range(seeds):
                    result = (bucket_simulate(window, cfg, seed, hard=hard) if model == "buckets" else
                              base_simulate(window, cfg, seed, stretch=stretch, hard=hard,
                                            aim=87.5 if aim is None else aim))
                    results.append({"start": window.start, "seed": seed,
                                    "live": window.start + R <= HALT_HOUR, **result})
            rows.append({"group": group, "config": name, "live": _summary([r for r in results if r["live"]]),
                         "all": _summary(results), "samples": results})
    return {"hours": n, "windows": len(starts), "live_windows": sum(s + R <= HALT_HOUR for s in starts),
            "independent_weeks": n / R, "stride": stride, "seeds": seeds, "demand": m, "rows": rows}


class HistoricalCast:
    """The sealed 2026 benchmark, never an operational seat ladder."""

    def __init__(self, coefficients=HISTORICAL_CAST):
        data = _json(coefficients)
        self.options, self.pools = data["options"], tuple(data["pools"])
        self.streams = tuple(self.options)
        self.index = {p: i for i, p in enumerate(self.pools)}
        self.fixed, self.classes = data["fixed"], data["classes"]
        self.gpt, self.signal = data["gpt"], data["sample_swarm"]
        self.levels = (1., .75, .5, .25, 0.)

    def load(self, path):
        rows = _json(path)
        hr0 = min(r["hr"] for r in rows)
        n = max(r["hr"] for r in rows) - hr0 + 1
        def zero():
            return {"fixed": [[0.] * n for _ in self.pools], **{s: [0.] * n for s in self.streams}}
        programs, baseline = defaultdict(zero), [[0.] * n for _ in self.pools]
        for r in rows:
            h, usd, provider, role = r["hr"] - hr0, r["usd"] or 0., r["provider"], r["role"]
            if r["prog"] == "_outside":
                if provider == "openai":
                    baseline[self.index["gpt"]][h] += usd * self.gpt
                elif provider in self.fixed:
                    pool, k = self.fixed[provider]
                    baseline[self.index[pool]][h] += usd * k
                continue
            p, cls = programs[r["prog"]], self.classes.get(role)
            if provider == "openai" and cls:
                p["g_" + cls][h] += usd
            elif provider == "anthropic" and cls:
                p["c_" + cls][h] += usd
            elif provider == "openai":
                p["fixed"][self.index["gpt"]][h] += usd * self.gpt
            elif provider in self.fixed:
                pool, k = self.fixed[provider]
                p["fixed"][self.index[pool]][h] += usd * k
        return n, baseline, dict(programs)

    def window(self, baseline, programs, start, m, small=15.):
        from types import SimpleNamespace
        span, big, tiny = range(start, start + R), {}, None
        for name, p in programs.items():
            total = sum(p[s][h] * self.options[s][0][2] for s in self.streams for h in span) + sum(
                p["fixed"][i][h] for i in range(len(self.pools)) for h in span)
            if total <= 0:
                continue
            cut = {"fixed": [[p["fixed"][i][h] for h in span] for i in range(len(self.pools))],
                   **{s: [p[s][h] for h in span] for s in self.streams}}
            if total < small / 13. / 2.:
                if tiny is None:
                    tiny = {"fixed": [[0.] * R for _ in self.pools], **{s: [0.] * R for s in self.streams}}
                for i in range(len(self.pools)):
                    tiny["fixed"][i] = [a + b for a, b in zip(tiny["fixed"][i], cut["fixed"][i])]
                for s in self.streams:
                    tiny[s] = [a + b for a, b in zip(tiny[s], cut[s])]
            else:
                big[name] = cut
        if tiny:
            big["_small"] = tiny
        base = [[baseline[i][h] for h in span] for i in range(len(self.pools))]
        base_hist = [[baseline[i][h] for h in range(max(0, start - 24), start)] for i in range(len(self.pools))]
        land = []
        for i in (self.index["gpt"], self.index["cl"]):
            total = sum(base[i])
            for p in big.values():
                total += sum(p["fixed"][i])
                total += sum(sum(p[s]) * self.options[s][0][2] for s in self.streams
                             if self.index[self.options[s][0][1]] == i)
            land.append(total)
        factor = m * 100. / max(land)
        progs = {name: {"fixed": [[v * factor for v in row] for row in p["fixed"]],
                        **{s: [v * factor for v in p[s]] for s in self.streams}} for name, p in big.items()}
        first = {name: next((h for h in range(R) if any(p[s][h] for s in self.streams) or
                            any(row[h] for row in p["fixed"])), R) for name, p in progs.items()}
        return SimpleNamespace(start=start, base=[[v * factor for v in row] for row in base],
                               base_hist=[[v * factor for v in row] for row in base_hist], progs=progs,
                               order=sorted(progs, key=lambda name: (first[name], name)))

    def permitted(self, stream, importance, company):
        options = self.options[stream]
        return [options[0]] + ([o for o in options[1:] if o[3] <= 11 - importance and not (company and o[4])]
                               if importance < 10 else [])

    def fill_order(self, options):
        pairs = []
        for s in self.streams:
            original = options[s][0]
            alternatives = [max(0, o[3] - original[3]) for o in options[s][1:]]
            pairs.append(((0, -(min(alternatives) if alternatives else 99)), s, original, 0))
            for o in options[s][1:]:
                difference = max(0, o[3] - original[3])
                pairs.append(((difference, 0), s, o, difference))
        pairs.sort(key=lambda row: row[0])
        return [(s, o, d) for _, s, o, d in pairs]

    def fit(self, fixed, flows, level, room, order, importance, slack=None):
        count = len(self.pools)
        load, moved = [level * fixed[i] for i in range(count)], [0.] * count
        if level == 0:
            return (0., 0., 0., load, None, moved)
        remaining = []
        for i in range(count):
            if load[i] > room[i] + 1e-9:
                return None
            remaining.append(room[i] - load[i])
        left = {s: level * flows[s] for s in self.streams}
        total, parts, risk = sum(left.values()), {s: [] for s in self.streams}, 0.
        for s, option, difference in order:
            work = left[s]
            if work <= 1e-12:
                continue
            i = self.index[option[1]]
            cap = remaining[i]
            alternative = slack is not None and option is not self.options[s][0]
            if alternative:
                cap = min(cap, slack[i] - moved[i])
            take = min(work, cap / option[2]) if cap > 0 else 0.
            if take > 1e-12:
                parts[s].append((option, take))
                remaining[i] -= take * option[2]
                load[i] += take * option[2]
                if alternative:
                    moved[i] += take * option[2]
                left[s] = work - take
                risk += take * difference
        if any(v > 1e-9 for v in left.values()):
            return None
        normalized = risk / (9. * total) if total > 0 else 0.
        fractions = {s: [(o, t / (level * flows[s])) for o, t in parts[s]] for s in self.streams if flows[s] > 0}
        return (level - (importance / 10.) * normalized, level, normalized, load, fractions, moved)

    def exact_look(self, active, forecast, cap, options, importance):
        from ortools.linear_solver import pywraplp
        solver = pywraplp.Solver.CreateSolver("SCIP")
        if solver is None:
            raise RuntimeError("OR-Tools SCIP backend unavailable")
        count, load, objective, keep = len(self.pools), [[] for _ in self.pools], [], {}
        # No solver or replay timeout: every historical row is allowed to finish.
        for rank, name in enumerate(active):
            fixed, flows = forecast[name]
            ys = [solver.BoolVar("") for _ in self.levels]
            solver.Add(sum(ys) == 1)
            level = sum(v * y for v, y in zip(self.levels, ys))
            value = sum(fixed) + sum(flows[s] * self.options[s][0][2] for s in self.streams)
            objective.append((1. - .001 * rank) * value * level)
            for i in range(count):
                if fixed[i] > 0:
                    load[i].append(fixed[i] * level)
            zs = {}
            for s in self.streams:
                if flows[s] <= 0:
                    continue
                original, row = options[name][s][0], []
                for option in options[name][s]:
                    z = solver.NumVar(0., flows[s], "")
                    row.append((option, z))
                    load[self.index[option[1]]].append(z * option[2])
                    difference = max(0, option[3] - original[3])
                    if difference:
                        objective.append(-(importance / 10.) * (difference / 9.) * original[2] * z)
                solver.Add(sum(z for _, z in row) == flows[s] * level)
                zs[s] = row
            keep[name] = ys, zs
        for i in range(count):
            if load[i]:
                solver.Add(sum(load[i]) <= cap[i])
        solver.Maximize(sum(objective))
        status = solver.Solve()
        chosen, total = {}, [0.] * count
        for name in active:
            fixed, _ = forecast[name]
            ys, zs = keep[name]
            level = max(zip((y.solution_value() for y in ys), self.levels))[1] if status in (
                pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE) else 0.
            vector, fractions = [level * fixed[i] for i in range(count)], {}
            for s, row in zs.items():
                got = [(o, z.solution_value()) for o, z in row if z.solution_value() > 1e-9]
                amount = sum(v for _, v in got)
                if level > 0 and amount > 0:
                    fractions[s] = [(o, v / amount) for o, v in got]
                    for o, v in got:
                        vector[self.index[o[1]]] += v * o[2]
            for i in range(count):
                total[i] += vector[i]
            chosen[name] = (level, level, 0., vector, fractions if level > 0 else None, [0.] * count)
        return chosen, total

    def simulate(self, win, importance, seed, *, solver="exact"):
        rng_seed, names, count = seed * 100003 + win.start, win.order, len(self.pools)
        used, theta = [0.] * count, {name: 1. for name in names}
        cast = {name: {s: [(self.options[s][0], 1.)] for s in self.streams} for name in names}
        pending = None
        looks = changes = moves = next_look = last_look = 0
        dry, fc, actual, plan_rate = [0] * count, [0.] * count, [0.] * count, [0.] * count
        served, demand = defaultdict(float), defaultdict(float)
        options = {name: {s: self.permitted(s, importance, name == self.signal) for s in self.streams}
                   for name in names}
        orders = {name: self.fill_order(options[name]) for name in names}
        for h in range(R):
            off = any(abs(actual[i] - fc[i]) > 1. and (actual[i] > 2 * fc[i] or actual[i] < .4 * fc[i])
                      for i in range(count))
            if h == next_look or (h > last_look and off):
                looks += 1
                last_look = h
                hz, left = min(HORIZON, R - h), R - h
                eps = math.exp(random.Random(rng_seed * 1000 + h).gauss(0., SIGMA))
                line = []
                for i in range(count):
                    history = win.base[i][max(0, h - 24):h] if h >= 6 else win.base_hist[i]
                    rate = sum(history) / len(history) if history else 0.
                    line.append(max(0., 87.5 - used[i] - rate * left) / left)
                forecast = {}
                for name in names:
                    p = win.progs[name]
                    fixed = [sum(p["fixed"][i][h:h + hz]) / hz * eps for i in range(count)]
                    flows = {s: sum(p[s][h:h + hz]) / hz * eps for s in self.streams}
                    if sum(fixed) + sum(flows.values()) > 0:
                        forecast[name] = fixed, flows
                active = [name for name in names if name in forecast]
                share, chosen, load = 1. / max(1, len(active)), {}, [0.] * count
                written = [0.] * count
                for name in active:
                    fixed, flows = forecast[name]
                    for i in range(count):
                        written[i] += fixed[i]
                    for s in self.streams:
                        original = self.options[s][0]
                        written[self.index[original[1]]] += flows[s] * original[2]
                slack = [max(0., line[i] - written[i]) for i in range(count)]
                def best(name, room, own_moved=None):
                    fixed, flows = forecast[name]
                    top = None
                    sl = [slack[i] + (own_moved[i] if own_moved else 0.) for i in range(count)]
                    for level in self.levels:
                        candidate = self.fit(fixed, flows, level, room, orders[name], importance, sl)
                        if candidate and (top is None or candidate[0] > top[0] + 1e-12):
                            top = candidate
                    return top
                if solver != "rule":
                    overbook = left / (hz + .5 * (SURV_CUM[left] - SURV_CUM[hz])) if left > hz else 1.
                    chosen, load = self.exact_look(active, forecast, [line[i] * overbook for i in range(count)],
                                                   options, importance)
                else:
                    for name in active:
                        candidate = best(name, [share * line[i] for i in range(count)])
                        chosen[name] = candidate
                        for i in range(count):
                            load[i] += candidate[3][i]
                            slack[i] -= candidate[5][i]
                    for overbook_on in (False, True):
                        overbook = (left / (hz + .5 * (SURV_CUM[left] - SURV_CUM[hz]))
                                    if overbook_on and left > hz else 1.)
                        for name in active:
                            current = chosen[name]
                            if overbook_on and name == active[0]:
                                for i in range(count):
                                    slack[i] += line[i] * (overbook - 1.)
                            candidate = best(name, [current[3][i] + line[i] * overbook - load[i]
                                                     for i in range(count)], current[5])
                            if candidate[0] > current[0] + 1e-12:
                                for i in range(count):
                                    load[i] += candidate[3][i] - current[3][i]
                                    slack[i] -= candidate[5][i] - current[5][i]
                                chosen[name] = candidate
                new_theta, new_cast = dict(theta), dict(cast)
                for name in active:
                    candidate = chosen[name]
                    new_theta[name] = candidate[1]
                    if candidate[4] is not None:
                        merged = dict(cast[name])
                        merged.update(candidate[4])
                        for s in candidate[4]:
                            if [o[0] for o, _ in merged[s]] != [o[0] for o, _ in cast[name][s]]:
                                moves += 1
                        new_cast[name] = merged
                if any(new_theta[name] != theta[name] for name in names):
                    changes += 1
                pending = h + 1, new_theta, new_cast
                plan_rate = [load[i] + (sum(win.base[i][max(0, h - 24):h]) / min(24, h) if h >= 6 else 0.)
                             for i in range(count)]
                next_look, fc, actual = h + HORIZON, [0.] * count, [0.] * count
            if pending and pending[0] <= h:
                theta, cast, pending = pending[1], pending[2], None
            spend = [win.base[i][h] for i in range(count)]
            for name in names:
                p, th = win.progs[name], theta[name]
                if th == 0:
                    for s in self.streams:
                        demand[s] += p[s][h]
                    continue
                for i in range(count):
                    if p["fixed"][i][h]:
                        spend[i] += th * p["fixed"][i][h]
                for s in self.streams:
                    work = p[s][h]
                    if work:
                        demand[s] += work
                        for option, fraction in cast[name][s]:
                            spend[self.index[option[1]]] += th * work * fraction * option[2]
            ok = [1.] * count
            for i in range(count):
                if used[i] + spend[i] > 95.:
                    part = spend[i] - win.base[i][h]
                    room = max(0., 95. - used[i] - win.base[i][h])
                    ok[i] = room / part if part > 0 else 0.
                    if R - h > 6 and part > .02:
                        dry[i] += 1
                    spend[i] = min(spend[i], max(0., 95. - used[i]))
                used[i] += spend[i]
                actual[i] += spend[i]
                fc[i] += plan_rate[i]
            for name in names:
                th, p = theta[name], win.progs[name]
                if th == 0:
                    continue
                for s in self.streams:
                    work = p[s][h]
                    if work:
                        for option, fraction in cast[name][s]:
                            served[s] += th * work * fraction * ok[self.index[option[1]]]
        return {"land": used, "all": sum(served.values()) / max(1e-9, sum(demand.values())),
                "cls": {c: sum(served[p + c] for p in ("g_", "c_")) /
                        max(1e-9, sum(demand[p + c] for p in ("g_", "c_")))
                        for c in ("doing", "cond", "sup")},
                "looks": looks, "changes": changes, "moves": moves, "dry": dry}


def _cast_expected(path):
    expected, multiple = {}, None
    for line in Path(path).read_text().splitlines():
        match = re.search(r"== demand ([\d.]+)x", line)
        if match:
            multiple = float(match[1])
        if multiple is not None and re.match(r"\s*(10|7|4|1)\s+\|", line):
            columns = line.split("|")
            importance = int(columns[0])
            expected[(multiple, importance)] = [float(v) for v in columns[1].split()] + [
                float(v) for v in columns[4].split()]
    return expected


# @beacon[
#   id=oc-allocator-replay@cast_regression,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Replays the sealed historical six-pool cast with a lazy optional OR-Tools import and compares every percentage column with its kept exact table without a timeout.,
# ]
def cast_regression(path, expected_path, *, solver="exact", stride=16, seeds=1):
    if solver == "exact":
        try:
            from ortools.linear_solver import pywraplp  # noqa: F401
        except ImportError:
            return {"skipped": "OR-Tools not installed", "rows": []}
    model = HistoricalCast()
    n, baseline, programs = model.load(path)
    expected = _cast_expected(expected_path)
    rows = []
    for multiple in (1.3, 1.8):
        windows = [model.window(baseline, programs, start, multiple) for start in range(0, n - R + 1, stride)]
        for importance in (10, 7, 4, 1):
            samples = [model.simulate(window, importance, seed, solver=solver)
                       for window in windows for seed in range(seeds)]
            percentages = [statistics.mean(r["land"][i] for r in samples) for i in range(len(model.pools))]
            percentages += [100 * statistics.mean(r["all"] for r in samples)]
            percentages += [100 * statistics.mean(r["cls"][c] for r in samples) for c in ("doing", "cond", "sup")]
            target = expected[(multiple, importance)]
            delta = max(abs(a - b) for a, b in zip(percentages, target))
            rows.append({"demand": multiple, "importance": importance, "percentages": percentages,
                         "max_delta": delta, "met": delta <= 1 if solver == "exact" else None,
                         "deferred_percent": 0., "lost_percent": 100 - percentages[6]})
    return {"rows": rows, "solver": solver, "windows": len(windows), "independent_weeks": n / R}


# @beacon[
#   id=oc-allocator-replay@reproduce,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reproduces the three published 85 percent bucket rows and the two original base rows from the frozen hourly extract with their original historical aims and caps.,
# ]
def reproduce(path, *, seeds=3, stride=8):
    buckets = replay_grid(path, {name: BUCKET_CONFIGS[name] for name in REPRODUCTION_ROWS},
                          seeds=seeds, stride=stride)
    base = replay_grid(path, {name: BASE_CONFIGS[name] for name in ("fable_w0.5", "pace_line+Qd")},
                       model="base", seeds=seeds, stride=stride)
    targets = {
        "shares as reservations, band 2h": (73.7, 66.8),
        "buckets + elastic, band 2h": (85.2, 85.4),
        "band 2h, pool relay 3h": (85.3, 85.5),
        "fable_w0.5": (87.3, 87.7),
        "pace_line+Qd": (87.8, 87.6),
    }
    rows = []
    for name, target in targets.items():
        candidates = buckets["rows"] + base["rows"]
        observed = [next(r["live"].get("landing") for r in candidates
                         if r["config"] == name and r["group"] == group) for group in GROUPS.values()]
        met = all(value is not None and abs(value - expected) <= .5 for value, expected in zip(observed, target))
        rows.append({"config": name, "target": target, "observed": observed, "met": met})
    return {"buckets": buckets, "base": base, "rows": rows, "published_grid": seeds == 3 and stride == 8}


def history_comparison(path):
    """History's own hourly decisions, at demand 1.0 in the replay's units."""
    n, baseline, programs = load(path)
    rows = []
    for group in GROUPS.values():
        landings = []
        for start in range(0, n - R + 1, 8):
            window = Window(n, baseline[group], programs[group], start, 1.)
            landings.append(sum(window.base) + sum(sum(t) for t in window.prog_traces.values()))
        rows.append({"group": group, "normalized_history": statistics.mean(landings),
                     "status": "not comparable",
                     "reason": "the frozen extract has API-value dollars, not measured pool landings",
                     "needed": "meter start and end readings in native units, limits and reset times for the same windows"})
    return rows


# @beacon[
#   id=oc-allocator-replay@acceptance_check,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Checks the published half-point tolerance and the current data-owned aim while exposing individual live-window misses waits lost work and the true overlapping-week sample size.,
# ]
def acceptance_check(reproduction, current, history, cast, aim):
    readings = []
    for row in current["rows"]:
        live = [sample for sample in row["samples"] if sample["live"]]
        outside = sum(abs(sample["landing"] - aim) > 2 for sample in live)
        waits_outside = sum(sample["waits"] >= 10 for sample in live)
        readings.append({"group": row["group"], **row["live"], "samples": len(live),
                         "outside_aim": outside, "outside_waits": waits_outside,
                         "mean_met": abs(row["live"]["landing"] - aim) <= 2,
                         "met": outside == 0 and waits_outside == 0})
    return {"a": all(r["met"] for r in reproduction["rows"]) if reproduction["published_grid"] else None,
            "b": history, "c": readings, "cast": cast}


def _show(reproduction, current, history, cast, check, aim):
    grid = reproduction["buckets"]
    print(f"Frozen history: {grid['hours']} hours · {grid['windows']} overlapping windows"
          f" at {grid['stride']} h stride · about {grid['independent_weeks']:.2f} independent weeks"
          f" · {grid['live_windows']} live windows · {grid['seeds']} seeds")
    print("(a) Published table: bucket aim 85, base aim 87.5 · demand 1.3×"
          + ("" if reproduction["published_grid"] else " · reduced grid, not the published acceptance run"))
    print("Rule | Claude observed / target | ChatGPT observed / target | within 0.5 points")
    for row in reproduction["rows"]:
        observed, target = row["observed"], row["target"]
        print(f"{row['config']} | {observed[0]:.2f} / {target[0]:.1f}"
              f" | {observed[1]:.2f} / {target[1]:.1f} | {'met' if row['met'] else 'not met'}")
    print("(b) History's own decisions · demand 1.0 · comparison tolerance ±3 points")
    for row in history:
        print(f"{row['group']}: {row['status']}: {row['reason']};"
              f" normalized history {row['normalized_history']:.1f} is a scaling identity, not a measured landing."
              f" Needed: {row['needed']}.")
    print(f"(c) Current aim {aim:g} · hard cap 100 · measured 3 h relay · demand 1.3×")
    for row in check["c"]:
        print(f"{row['group']}: live landing {row['landing']:.2f}"
              f" (range {row['minimum']:.2f}–{row['maximum']:.2f});"
              f" mean {'within' if row['mean_met'] else 'outside'} 2 points;"
              f" {row['outside_aim']}/{row['samples']} runs outside;"
              f" waits {row['waits']:.2f} a week, maximum {row['max_waits']};"
              f" {row['outside_waits']} runs at ten waits or more"
              f" · {'met' if row['met'] else 'finding for the thresholds, nothing changed'}")
    print("(d) Work in normalized replay units, mean per window (not API dollars or seat-hours):")
    print("Model / rule / pool | served | deferred (served late) | lost before horizon | discarded | unfinished at horizon")
    for model, report in (("base", reproduction["base"]), ("buckets", reproduction["buckets"]), ("current aim", current)):
        for row in report["rows"]:
            stats = row["all"]
            print(f"{model} / {row['config']} / {row['group']} | " +
                  " | ".join(f"{stats[k]:.2f}" for k in ("work", "deferred", "lost", "discarded", "unfinished")))
    print("Deferred counts work actually served after its original trace hour, once per served amount."
          " Lost before horizon = discarded by the original throttle/cap plus unfinished at the reset;"
          " unfinished can run later, and is not claimed permanently destroyed."
          " The base model discards throttled work unless stretched; the bucket model defers it.")
    print("The 44 overlapping windows cover about three independent weeks, not 44 independent trials;"
          " per-window rescaling ranks rules, it does not calibrate subscription points.")
    print("Cast: historical cast ordering from the 2026 replay, not Dan's policy"
          " (Grok is never placed above GLM)")
    if cast.get("skipped"):
        print("skipped: " + cast["skipped"])
    else:
        print(f"Cast: {cast['windows']} overlapping windows · about {cast['independent_weeks']:.2f} independent weeks"
              f" · solver {cast['solver']} · compared with run_exact.txt within 1 point")
        print("Demand / importance | gpt cl grok kimi glm go / work doing conductor support (%) | comparison | deferred / lost (%)")
        for row in cast["rows"]:
            verdict = ("met" if row["met"] else "not met") if row["met"] is not None else "rule run, not exact comparison"
            print(f"{row['demand']} / {row['importance']} | " +
                  " ".join(f"{v:.2f}" for v in row["percentages"]) +
                  f" | {verdict}, maximum delta {row['max_delta']:.2f}"
                  f" | {row['deferred_percent']:.2f} / {row['lost_percent']:.2f}")


# @beacon[
#   id=oc-allocator-replay@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Runs the frozen reproduction history comparison current-aim acceptance and optional historical cast benchmark without a timeout ledger write or dependency installation.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh allocator replay", description=__doc__)
    parser.add_argument("--data", default=str(FIXTURES / "hourly.json"), help="frozen hourly extract")
    parser.add_argument("--roles", default=str(FIXTURES / "hourly_roles.json"), help="frozen cast extract")
    parser.add_argument("--expected", default=str(FIXTURES / "run_exact.txt"), help="kept cast table")
    parser.add_argument("--seeds", type=int, default=3, help="bucket and base seeds; published table uses three")
    parser.add_argument("--stride", type=int, default=8, help="window stride in hours; published table uses eight")
    parser.add_argument("--cast-stride", type=int, default=16, help="cast table's window stride")
    parser.add_argument("--cast-seeds", type=int, default=1, help="cast table's seeds")
    parser.add_argument("--solver", choices=["exact", "rule"], default="exact", help="historical cast solver only")
    parser.add_argument("--json", action="store_true", help="print all samples and comparisons")
    args = parser.parse_args(argv)
    from allocator_providers import load_provider_data
    aim = load_provider_data()["defaults"]["landing_aim"] * 100
    reproduction = reproduce(args.data, seeds=args.seeds, stride=args.stride)
    current = replay_grid(args.data, {"band 2h, pool relay 3h": BUCKET_CONFIGS["band 2h, pool relay 3h"]},
                          seeds=args.seeds, stride=args.stride, aim=aim, hard=100.)
    history = history_comparison(args.data)
    cast = cast_regression(args.roles, args.expected, solver=args.solver, stride=args.cast_stride, seeds=args.cast_seeds)
    check = acceptance_check(reproduction, current, history, cast, aim)
    if args.json:
        print(json.dumps({"reproduction": reproduction, "current": current, "check": check},
                         ensure_ascii=False, sort_keys=True, indent=2))
    else:
        _show(reproduction, current, history, cast, check, aim)
    return 0  # A finding is reported, never a refusal to finish the other checks.


if __name__ == "__main__":
    raise SystemExit(main())
