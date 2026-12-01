"""Demand rev 3 arithmetic and read-only fixtures; never use the live ledger."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import statistics
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import allocator_telemetry as t
from test_allocator_telemetry import db, session, call, mock_fits, fixed_fleet, DAY, NOW, hours

START = datetime(2026, 11, 3, tzinfo=timezone.utc).timestamp()
END = START + 14 * DAY


def unit_measurement(monkeypatch):
    """Keep the native quotient visible without the multiplier moving it."""
    mock_fits(monkeypatch, t)
    fixed_fleet(monkeypatch, t, 1)
    monkeypatch.setattr(t, "_program_multipliers", lambda *a, **k: {"rows": []})


def test_weighted_quantile_uses_first_reaching_value():
    assert t._weighted_quantile([], .9) is None
    pairs = [(3, 1), (1, 8), (2, 1)]
    assert t._weighted_quantile(pairs, .9) == 2
    assert t._weighted_quantile(pairs, .5) == t._weighted_median(pairs) == 1


def test_f24_split_removes_150_hour_gap_and_preserves_fleet_and_conductor(db, monkeypatch):
    mock_fits(monkeypatch, t)
    for sid, role in (("worker", "implementer"), ("conductor", "Conductor")):
        session(db, sid, role=role)
        call(db, sid, START, duration=2 * 3600000, api=None)
        call(db, sid, START + 152 * 3600, index=1, duration=2 * 3600000, api=None)
    before = t.program_multipliers(db, START, END)
    calls = t._priced(t._rows(db, START, END), {})
    runs = {r["role"]: r for r in t._runs(calls, START, END, conductor_cut=False)}
    assert runs["implementer"]["seat_hours"] == runs["Conductor"]["seat_hours"] == 154
    stretches = t._demand_stretches(runs["implementer"], 2, END)
    assert len(stretches) == 2
    assert sum(r["seat_hours"] for r in stretches) == 4
    assert all(t._key(r) == t._key(runs["implementer"]) for r in stretches)
    result = t.derive_demand_language(db)
    days = result["program_days"]
    assert [(r["day"], r["h"], r["h6"], r["peak_count"]) for r in days] == [
        ("2026-11-03", 2, 2, 1), ("2026-11-09", 2, 2, 1)]
    assert t.program_multipliers(db, START, END) == before
    assert t._runs(calls, START, END, conductor_cut=False) == list(runs.values())


def test_split_trailing_gap_before_seat_change_and_exact_boundary(db, monkeypatch):
    mock_fits(monkeypatch, t)
    session(db, "switch")
    call(db, "switch", START, duration=3600000, api=None)
    call(db, "switch", START + 10 * 3600, index=1, level="high", duration=3600000, api=None)
    runs = t._runs(t._priced(t._rows(db, START, END), {}), START, END, conductor_cut=False)
    assert runs[0]["seat_hours"] == 10
    assert t._demand_stretches(runs[0], 2, END)[0]["seat_hours"] == 1
    # Exactly two hours is not a cut, and only the actual long gap is removed.
    session(db, "edge")
    for i, hour in enumerate((0, 3, 8)):
        call(db, "edge", START + hour * 3600, index=i, duration=3600000, api=None)
    run = next(r for r in t._runs(t._priced(t._rows(db, START, END), {}), START, END,
                                  conductor_cut=False) if r["session_id"] == "edge")
    parts = t._demand_stretches(run, 2, END)
    assert [r["seat_hours"] for r in parts] == [4, 1]
    assert [len(r["members"]) for r in parts] == [2, 1]


def test_f15_band_edges_thin_centres_roles_and_sample_swarm(db, monkeypatch):
    mock_fits(monkeypatch, t)
    for i, (role, duration) in enumerate((("implementer", .25), ("QUICK_worker", .5),
                                         ("repair-leg", 2), ("spike", 12),
                                         ("prose worker", 1), ("repair", 1),
                                         ("unknown", 1))):
        sid = f"role-{i}"
        session(db, sid, role=role, program=f"[ap:R{i}]")
        call(db, sid, START, duration=duration * 3600000, api=None)
    for sid, program, stamp in (("excluded root", "[ap:SWSMP1]", None),
                                 ("excluded stamp", "[ap:OTHER]", "[ap:SWSMP1]")):
        session(db, sid, program=program, stamp_program=stamp)
        call(db, sid, START, api=None)
    report = t.derive_demand_language(db)
    assert [(r["h"], r["band"]) for r in report["program_days"]] == [
        (.25, "occasional"), (.5, "daily"), (2, "working"), (12, None)]
    for word, centre in (("occasional", .25), ("daily", 1), ("working", 6)):
        value = report["words"][word]
        assert value["program_days"] == 1
        assert value["median_h"] == centre
        assert value["d"] == centre / 24
        assert value["d90"] == min(6, centre) / 6
        assert value["label"] == "prior (thin band)"
    assert report["counts"]["excluded_calls"] == 2
    assert report["counts"]["primary_calls"] == 4
    assert report["counts"]["excluded_primary_role_calls"] == {"prose worker": 1, "repair": 1}
    assert len(report["queries"]["rows"]) == 2


def test_f15_populated_bands_use_native_equivalents_and_cap_word_burst(db, monkeypatch):
    unit_measurement(monkeypatch)
    for word, values in (("occasional", [.1, .2, .3, .4, .45]),
                          ("daily", [.5, .75, 1, 1.25, 1.5]),
                          ("working", [3, 4, 5, 6, 7])):
        for i, value in enumerate(values):
            sid = f"{word}-{i}"
            session(db, sid, program=f"[ap:{word}{i}]")
            call(db, sid, START, duration=3600000, api=value)
    report = t.derive_demand_language(db)
    for word, h, h6 in (("occasional", .3, .45), ("daily", 1, 1.5), ("working", 5, 7)):
        row = report["words"][word]
        assert row["program_days"] == 5
        assert row["median_h"] == pytest.approx(h)
        assert row["p90_h6"] == pytest.approx(h6)
        assert row["d"] == pytest.approx(h / 24)
        assert row["d90_uncapped"] == pytest.approx(h6 / 6)
        assert row["d90"] == pytest.approx(min(1, h6 / 6))
        assert row["label"] == "stated"


@pytest.mark.parametrize("conductor_hours,life_hours,expected", [(1, 20, .1), (3, 1, 1)])
def test_f15_quick_prior_floor_and_cap_over_whole_life(db, monkeypatch, conductor_hours, life_hours, expected):
    mock_fits(monkeypatch, t)
    session(db, "c", role="Conductor")
    session(db, "w", role="quick worker")
    # The first call predates P, but the root qualifies through its worker in P.
    at = START - 3600
    call(db, "c", at, api=None, duration=conductor_hours * 3600000)
    call(db, "w", at + life_hours * 3600, api=None, duration=0)
    report = t.derive_demand_language(db)
    quick = report["quick_conductor"]
    assert quick["population_count"] == 1
    assert quick["raw_median"] == pytest.approx(conductor_hours / life_hours)
    assert quick["prior"] == expected
    assert quick["population"][0]["life_hours"] == life_hours


def test_f15_peak_uses_split_spans_and_whole_day_windows(db, monkeypatch):
    mock_fits(monkeypatch, t)
    for sid, hour in (("a", 0), ("b", 1), ("c", 23)):
        session(db, sid)
        call(db, sid, START + hour * 3600, duration=2 * 3600000, api=None)
    report = t.derive_demand_language(db)
    row = report["program_days"][0]
    assert row["peak_count"] == 2
    assert row["h"] == 2.5  # Four hours early and one before this day's midnight.
    assert row["h6"] == 2


def test_derivation_cli_is_one_read_only_snapshot(db, monkeypatch, capsys):
    import oc_allocator
    import usage_db_store
    mock_fits(monkeypatch, t)
    session(db, "one")
    call(db, "one", START, api=None)
    db.commit()
    path = db.execute("PRAGMA database_list").fetchone()[2]
    before = list(db.iterdump())
    connect = sqlite3.connect
    opened = []

    def readonly(path, **kwargs):
        opened.append((path, kwargs))
        return connect(path, **kwargs)

    monkeypatch.setattr(t.sqlite3, "connect", readonly)
    monkeypatch.setattr(usage_db_store, "connect", lambda *_: pytest.fail("No migrating owner"))
    assert oc_allocator.main(["telemetry", "demand", "--derive", "--db", path]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["since"] == "2026-11-03T00:00:00Z"
    assert report["until"] == "2026-11-17T00:00:00Z"
    assert len(opened) == 1 and opened[0][0].endswith("?mode=ro") and opened[0][1]["uri"]
    assert list(db.iterdump()) == before


def test_derivation_does_not_write_and_is_deterministic(db, monkeypatch):
    mock_fits(monkeypatch, t)
    session(db, "one")
    call(db, "one", START, api=None)
    db.commit()
    db.execute("PRAGMA query_only=ON")
    before = db.total_changes
    assert t.derive_demand_language(db) == t.derive_demand_language(db)
    assert db.total_changes == before


def test_f15_committed_output_has_every_day_and_reproducible_word_arithmetic():
    path = Path(__file__).parent / "fixtures/allocator/demand/derivation-2026-11-03-2026-11-17.json"
    text = path.read_text(encoding="utf-8")
    report = json.loads(text)
    assert text == json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert report["since"] == "2026-11-03T00:00:00Z"
    assert report["until"] == "2026-11-17T00:00:00Z"
    assert len(report["code_commit"]) == 40
    assert len(report["queries"]["rows"]) == 2
    assert report["counts"]["program_days"] == len(report["program_days"])
    assert len({(r["program"], r["day"]) for r in report["program_days"]}) == len(report["program_days"])
    assert not any(r["program"] == "[ap:SWSMP1]" for r in report["program_days"])
    for word in ("daily", "occasional", "working"):
        rows = [r for r in report["program_days"] if r["band"] == word]
        value = report["words"][word]
        assert value["program_days"] == len(rows)
        assert value["median_h"] == statistics.median(r["h"] for r in rows)
        p90 = sorted(r["h6"] for r in rows)[math.ceil(.9 * len(rows)) - 1]
        assert value["p90_h6"] == p90
        assert value["d"] == value["median_h"] / 24
        assert value["d90_uncapped"] == max(value["d"], p90 / 6)
        assert value["d90"] == min(1, value["d90_uncapped"])
    quick = report["quick_conductor"]
    assert quick["raw_median"] == statistics.median(r["ratio"] for r in quick["population"])
    assert quick["prior"] == max(.1, min(1, quick["raw_median"]))


def demand_program(root="[ap:P]", *, label="stated", d=.03703782074797824, d90=.2356161795390289):
    return {"root": root, "primary_roles": ["implementer", "quick_worker", "repair_leg", "spike"],
            "conductor_roles": ["conductor"],
            "prior": {"d": d, "d90": d90, "conductor": .3, "label": label},
            "constants": {"burst_floor_hours": 2.25, "burst_window_hours": 6, "conductor_min": .1,
                          "support_min": .01, "duty_min": .01, "idle_split_hours": 2,
                          "prior_weight_days": 1}}


def looks(start, count, lines=1):
    return [[start + i * 900, lines] for i in range(count)]


def demand(db, since, until, timeline, program=None):
    return t.program_demand(db, since, until, programs={"p": program or demand_program()},
                            exposure={"p": timeline})["p"]


def test_report_keys_and_native_equivalent_hours_with_clamped_multiplier(db, monkeypatch):
    unit_measurement(monkeypatch)
    session(db, "worker", role="QUICK-worker")
    call(db, "worker", NOW - 3600, api=4, duration=3600000)
    session(db, "c", role="Conductor")
    call(db, "c", NOW - 3600, api=.4, duration=3600000)
    monkeypatch.setattr(t, "_program_multipliers", lambda *a, **k: {
        "rows": [{"program": "[ap:P]", "pool": "ledger:go", "m": 2}]})
    report = demand(db, NOW - DAY, NOW, looks(NOW - 3600, 4))
    assert set(report) == {"duty", "duty_label", "burst", "burst_label", "conductor", "conductor_label",
                           "guard", "evidence", "measures"}
    assert set(report["guard"]) == {"tripped", "last_6h_line_hours", "threshold_line_hours"}
    assert set(report["evidence"]) == {"exposure_line_hours", "evidence_days", "windows"}
    assert set(report["measures"]) == {"H", "Hc", "Ec", "q", "L_last"}
    assert report["measures"]["H"] == pytest.approx(2 * t._weight(NOW - 3600, NOW))
    assert report["measures"]["Hc"] == pytest.approx(.2 * t._weight(NOW - 3600, NOW))
    assert report["guard"]["last_6h_line_hours"] == pytest.approx(2)
    assert report["duty"] < 1  # The guard is reported, never applied here.


@pytest.mark.parametrize("timeline,label", [([], "stated"), (looks(NOW - DAY, 96, 0), "prior"),
                                           ([], "prior (no relay population yet)")])
def test_no_exposure_keeps_priors_and_labels_but_recent_use_trips_zero_line_guard(
        db, monkeypatch, timeline, label):
    mock_fits(monkeypatch, t)
    session(db, "one")
    call(db, "one", NOW - 3600, api=None)
    report = demand(db, NOW - 14 * DAY, NOW, timeline, demand_program(label=label))
    assert report["duty"] == demand_program()["prior"]["d"]
    assert report["burst"] == demand_program()["prior"]["d90"]
    assert report["conductor"] == .3
    assert report["duty_label"] == report["burst_label"] == report["conductor_label"] == label
    assert report["measures"] == {"H": 0, "Hc": 0, "Ec": 0, "q": None, "L_last": 0}
    assert report["guard"]["tripped"] and report["guard"]["last_6h_line_hours"] == 1
    assert report["guard"]["threshold_line_hours"] == 0


def test_f22_exposure_one_missing_look_bridges_two_remove_quarter_hour():
    start, until = NOW - 6 * 3600, NOW
    full = looks(start, 24)
    one = [e for i, e in enumerate(full) if i != 8]
    two = [e for i, e in enumerate(full) if i not in (8, 9)]
    totals = []
    for timeline in (full, one, two):
        first, segments, last = t._demand_exposure(timeline, start, until)
        totals.append((t._demand_exposure_hours(segments, first, until),
                       t._demand_exposure_hours(segments, first, until, until=until)))
        assert last == 1
    assert [r[0] for r in totals] == [6, 6, 5.75]
    assert totals[0][1] == pytest.approx(hours(start, until))
    assert totals[1][1] == pytest.approx(totals[0][1])
    assert totals[0][1] - totals[2][1] == pytest.approx(hours(start + 9 * 900, start + 10 * 900))


def test_f23_zero_looks_before_first_exposure_are_never_evidence(db, monkeypatch):
    mock_fits(monkeypatch, t)
    start = NOW - DAY
    session(db, "hour")
    call(db, "hour", start + 60, duration=59 * 60000, api=None)
    waiting = looks(start - 3 * DAY, 3 * 96, 0)
    for look in range(97):
        now = start + look * 900
        timeline = looks(start, look)
        report = demand(db, now - 14 * DAY, now, waiting + timeline)
        baseline = demand(db, now - 14 * DAY, now, timeline)
        assert report == baseline
        assert report["duty_label"] == report["burst_label"] == report["conductor_label"] == "stated"
        if look == 1:
            assert report["duty"] < .05
    long = demand(db, NOW - 14 * DAY, start + 27 * 3600, looks(start, 108))
    assert long["evidence"]["evidence_days"] > 1
    assert long["duty_label"] == long["burst_label"] == long["conductor_label"] == "measured"


def test_f23_first_quarter_hour_keeps_the_word_not_three_waiting_days(db, monkeypatch):
    mock_fits(monkeypatch, t)
    start = NOW - 900
    session(db, "hour")
    call(db, "hour", start + 60, duration=59 * 60000, api=None)
    row = demand(db, NOW - 14 * DAY, NOW, looks(start - 3 * DAY, 288, 0) + [[start, 1]])
    assert row["duty"] < .05, row
    assert row["duty_label"] == "stated"


def test_f11_daily_hour_stays_quiet_and_flat_out_trips_by_tenth_look(db, monkeypatch):
    mock_fits(monkeypatch, t)
    start = NOW - 6 * 3600
    session(db, "daily")
    call(db, "daily", start, duration=3600000, api=None)
    quiet = demand(db, NOW - 14 * DAY, NOW, looks(start, 24))
    assert not quiet["guard"]["tripped"]  # Also valid for the adapter's T = 0.2 hours.
    assert quiet["guard"]["last_6h_line_hours"] == 1
    assert quiet["guard"]["threshold_line_hours"] == 2.25
    session(db, "busy", program="[ap:BUSY]")
    call(db, "busy", start, duration=10 * 900000, api=None)
    trips = []
    for look in range(1, 11):
        now = start + look * 900
        row = demand(db, now - 14 * DAY, now, looks(start, look), demand_program(root="[ap:BUSY]"))
        trips.append(row["guard"]["tripped"])
        assert row["guard"]["last_6h_line_hours"] == look / 4
        assert row["guard"]["threshold_line_hours"] == 2.25
        assert row["duty"] < 1 and row["burst"] < 1
    assert trips == [False] * 9 + [True]


def test_f11_halted_week_does_not_lower_any_figure(db, monkeypatch):
    mock_fits(monkeypatch, t)
    start = NOW - 8 * DAY
    session(db, "daily")
    call(db, "daily", start, duration=3600000, api=None)
    baseline = looks(start, 24) + [[start + 6 * 3600, 0]]
    halted = baseline + looks(start + 6 * 3600 + 900, 7 * 96, 0)
    assert demand(db, NOW - 14 * DAY, NOW, halted) == demand(db, NOW - 14 * DAY, NOW, baseline)


def test_f24_report_windows_and_guard_see_two_working_stretches_not_idle(db, monkeypatch):
    mock_fits(monkeypatch, t)
    start = NOW - 154 * 3600
    session(db, "resumed")
    call(db, "resumed", start, duration=2 * 3600000, api=None)
    call(db, "resumed", start + 152 * 3600, index=1, duration=2 * 3600000, api=None)
    timeline = looks(start, 154 * 4)
    report = demand(db, NOW - 14 * DAY, NOW, timeline)
    expected = hours(start, start + 2 * 3600) + hours(NOW - 2 * 3600, NOW)
    assert report["measures"]["H"] == pytest.approx(expected), report
    assert report["guard"]["last_6h_line_hours"] == 2
    assert report["guard"]["threshold_line_hours"] == 2.25
    assert not report["guard"]["tripped"]
    assert report["duty"] < .05
    calls = t._priced(t._rows(db, NOW - 14 * DAY, NOW), {})
    run = t._runs(calls, NOW - 14 * DAY, NOW, conductor_cut=False)[0]
    stretches = [t._demand_equivalents(r, {}, {}, NOW) for r in t._demand_stretches(run, 2, NOW)]
    assert t._demand_window_hours(stretches, start + 3 * 3600, start + 9 * 3600) == 0
    assert t._demand_window_hours(stretches, NOW - 6 * 3600, NOW) == 2


def test_burst_quantile_formula_and_prior_weight_apply_for_every_window_count(db, monkeypatch):
    mock_fits(monkeypatch, t)
    start = NOW - 2 * DAY
    session(db, "one")
    call(db, "one", start, duration=3600000, api=None)
    program = demand_program()
    program["constants"]["prior_weight_days"] = 2
    row = demand(db, NOW - 14 * DAY, NOW, looks(start, 192, 2), program)
    e, days, h = row["evidence"]["exposure_line_hours"], row["evidence"]["evidence_days"], row["measures"]["H"]
    e0 = 2 * e / days
    assert row["duty"] == pytest.approx((h + program["prior"]["d"] * e0) / (e + e0))
    assert row["measures"]["Ec"] == pytest.approx(e / 2)
    assert row["evidence"]["windows"] == 43
    n, q = row["evidence"]["windows"], row["measures"]["q"]
    assert row["burst"] == pytest.approx(min(1, max(row["duty"], (
        n * q + 48 * program["prior"]["d90"]) / (n + 48))))
    assert row["duty_label"] == "measured"


def test_thin_missing_and_unpriced_programs_never_take_down_other_reports(db, monkeypatch):
    mock_fits(monkeypatch, t)
    session(db, "unpriced")
    call(db, "unpriced", NOW - 3600, api=None)
    invalid = demand_program()
    del invalid["constants"]["idle_split_hours"]
    queue = demand_program(root=None, label="prior")
    db.commit()
    db.execute("PRAGMA query_only=ON")
    programs = {"bad": invalid, "p": demand_program(), "queued": queue}
    exposures = {k: looks(NOW - 2 * DAY, 192) for k in programs}
    before = json.dumps([programs, exposures], sort_keys=True)
    row = t.program_demand(db, NOW - 14 * DAY, NOW, programs=programs, exposure=exposures)
    assert set(row) == {"p", "queued"}
    assert row["p"]["duty_label"] == "measured"  # No call-count or price gate.
    assert row["p"]["measures"]["H"] == pytest.approx(hours(NOW - 3600, NOW))
    assert row["queued"]["measures"]["H"] == 0
    assert json.dumps([programs, exposures], sort_keys=True) == before
    assert row == t.program_demand(db, NOW - 14 * DAY, NOW, programs=programs, exposure=exposures)


def test_conductor_is_not_split_and_primary_and_conductor_clamps_hold(db, monkeypatch):
    mock_fits(monkeypatch, t)
    start = NOW - 154 * 3600
    session(db, "c", role="Conductor")
    for index, hour in enumerate((0, 152)):
        call(db, "c", start + hour * 3600, index=index, duration=2 * 3600000, api=None)
    row = demand(db, NOW - 14 * DAY, NOW, looks(start, 154 * 4))
    assert row["measures"]["Hc"] == pytest.approx(hours(start, NOW))
    assert row["duty"] >= .01 and .1 <= row["conductor"] <= 1
    no_evidence = demand_program(d=0, d90=0)
    no_evidence["prior"]["conductor"] = 9
    clamped = demand(db, NOW - 14 * DAY, NOW, [], no_evidence)
    assert clamped["duty"] == clamped["burst"] == .01
    assert clamped["conductor"] == 1


def test_demand_cli_reads_small_problem_and_state_and_filters_root(db, tmp_path, monkeypatch, capsys):
    import oc_allocator
    mock_fits(monkeypatch, t)
    session(db, "one")
    call(db, "one", NOW - 3600, api=None)
    db.commit()
    path = db.execute("PRAGMA database_list").fetchone()[2]
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    compiled = demand_program()
    p = {"key": "p", "program": compiled["root"], "demand": {
        "prior": compiled["prior"], "constants": compiled["constants"]},
         "ladders": {"implementers": {"roles": compiled["primary_roles"]},
                     "lead": {"roles": ["Conductor"]}}}
    looks_dir = tmp_path / "looks"
    looks_dir.mkdir()
    (looks_dir / "last.problem.json").write_text(json.dumps({"programs": [p, {"key": "absent"}]}))
    (looks_dir / "last.json").write_text("Do not read the full look.")
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"last_allocation": "looks/last.json",
                                     "programs": {"p": {"demand_exposure": looks(NOW - 3600, 4)}}}))
    before = state_path.read_bytes()
    args = ["telemetry", "demand", "--program", "[ap:P]", "--db", path,
            "--until", "2026-11-16T12:00:00Z"]
    assert oc_allocator.main(args + ["--json"]) == 0
    row = json.loads(capsys.readouterr().out)
    assert set(row) == {"p"}
    assert row["p"]["evidence"]["exposure_line_hours"] == pytest.approx(hours(NOW - 3600, NOW))
    assert oc_allocator.main(args) == 0
    text = capsys.readouterr().out
    assert "duty" in text and "stated" in text and "burst" in text and "the Conductor figure" in text
    assert state_path.read_bytes() == before
    assert oc_allocator.main(["telemetry", "demand", "--program", "missing", "--db", path]) == 0
    assert "No matching program" in capsys.readouterr().out


def test_existing_reports_keep_base_bytes(db, monkeypatch, tmp_path):
    """Compare complete reports with the base implementations on identical private inputs."""
    import subprocess
    import types

    def base_at(commit):
        module = types.ModuleType("allocator_telemetry_base")
        source = subprocess.check_output(
            ["git", "show", f"{commit}:scripts/allocator_telemetry.py"], text=True,
            cwd=Path(__file__).resolve().parent)
        exec(compile(source, f"<allocator telemetry {commit}>", "exec"), module.__dict__)
        return module

    old = base_at("61293a27")
    priced = base_at("c6a2e63a")  # GPT-6.2 context-tier rates became part of the seat_rates contract.
    catalog = tmp_path / ".cache/opencode/models.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps({"fixture": {"models": {"sample": {"cost": {"input": 1, "output": 2}}}}}))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "subscriptions.json"))
    for module in (t, old, priced):
        mock_fits(monkeypatch, module)
    for sid, role, api in (("worker", "implementer", 2), ("lead", "Conductor", .3),
                            ("missing", "quick worker", None)):
        session(db, sid, role=role)
        call(db, sid, NOW - 7200, api=api)
    for name in ("seat_rates", "seat_speed", "program_multipliers", "program_daily_costs",
                 "daily_reserve"):
        current = getattr(t, name)(db, NOW - 14 * DAY, NOW)
        baseline = getattr(priced if name == "seat_rates" else old, name)(db, NOW - 14 * DAY, NOW)
        assert json.dumps(current, sort_keys=True) == json.dumps(baseline, sort_keys=True), name
    # The blocks report names each role's row since M1a Leg 7 (Meta's one table keyed by row, ruling [ap:72T3YU]
    # item 3): its roles, blocks and counts are the base's; the row and how it was read are new columns.
    keep = lambda rows: {r["role"]: (r["block"], r["calls"], r["sessions"]) for r in rows}  # noqa: E731
    assert keep(t.role_blocks(db, NOW - 14 * DAY, NOW)["rows"]) == keep(old.role_blocks(db, NOW - 14 * DAY, NOW)["rows"])
    assert old._weighted_median.__code__.co_code == t._weighted_median.__code__.co_code
