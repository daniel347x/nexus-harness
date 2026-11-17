"""Demand rev 3 arithmetic and read-only fixtures; never use the live ledger."""
from __future__ import annotations

from datetime import datetime, timezone
import json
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
        p90 = sorted(r["h6"] for r in rows)[__import__("math").ceil(.9 * len(rows)) - 1]
        assert value["p90_h6"] == p90
        assert value["d"] == value["median_h"] / 24
        assert value["d90_uncapped"] == max(value["d"], p90 / 6)
        assert value["d90"] == min(1, value["d90_uncapped"])
    quick = report["quick_conductor"]
    assert quick["raw_median"] == statistics.median(r["ratio"] for r in quick["population"])
    assert quick["prior"] == max(.1, min(1, quick["raw_median"]))
