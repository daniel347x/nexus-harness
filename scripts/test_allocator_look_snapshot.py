"""Exact report parity and window ownership for look-local preparation."""
from __future__ import annotations

import copy
import json

import pytest

import allocator_telemetry as telemetry
from test_allocator_telemetry import db, session, call, fit, DAY


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def reports(db, start, now, cells_since, reserve_since, demand, exposure, prepared=None):
    long = {} if prepared is None else {"prepared": prepared["long"]}
    reserve = {} if prepared is None else {"prepared": prepared["reserve"]}
    return {
        "rates": telemetry.seat_rates(db, start, now, **long),
        "speed": telemetry.seat_speed(db, start, now, **long),
        "multipliers": telemetry.program_multipliers(db, start, now, **long),
        "reserve": telemetry.daily_reserve(db, reserve_since, now, **reserve),
        "demand": telemetry.program_demand(db, start, now, programs=demand, exposure=exposure, **long),
        "priced_cells": prepared["priced_cells"] if prepared is not None else telemetry._priced(
            telemetry._rows(db, cells_since, now),
            telemetry._pool_fits(telemetry.quota_fits(db, start, now))),
    }


@pytest.mark.parametrize("gap_days", [0.5, 20])
def test_p2_shared_snapshot_preserves_every_report_and_distinct_windows(db, monkeypatch, gap_days):
    now = telemetry.PRELOAD_REWRITE_AT + 10 * DAY
    start, reserve_since, cells_since = now - 14 * DAY, now - 7 * DAY, now - gap_days * DAY
    fit_calls = []
    def fits(_db, since, until):
        fit_calls.append((since, until))
        return list(fit(0.05 if since == start else 0.2).values())
    monkeypatch.setattr(telemetry, "quota_fits", fits)
    for sid, role, root in (("c", "Conductor", "[ap:ROOT1]"),
                             ("p", "implementer", "[ap:ROOT1]"),
                             ("outside", "helper", "manager:outside")):
        session(db, sid, role=role, program=root, level="max")
        for index, at in enumerate((now - 19 * DAY, start, telemetry.PRELOAD_REWRITE_AT - 1,
                                    telemetry.PRELOAD_REWRITE_AT, reserve_since, now - 3600, now)):
            call(db, sid, at, index=index, provider="anthropic", account="personal",
                 api=index + 1, duration=1800000, level="default")
    db.commit()
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    demand = {"p": {"root": "[ap:ROOT1]", "primary_roles": ["implementer"],
                    "conductor_roles": ["Conductor"],
                    "prior": {"d": .2, "d90": .8, "conductor": .5, "label": "stated"},
                    "constants": {"burst_floor_hours": 2.25, "burst_window_hours": 6,
                                  "conductor_min": .1, "duty_min": .01,
                                  "idle_split_hours": 2, "prior_weight_days": 1}}}
    exposure = {"p": [[now - 7200, 1], [now - 3600, 2]]}
    expected = reports(db, start, now, cells_since, reserve_since, demand, exposure)
    fit_calls.clear()
    reads = []
    original = telemetry._rows
    def rows(*args):
        reads.append(args[1:])
        return original(*args)
    monkeypatch.setattr(telemetry, "_rows", rows)
    prepared = telemetry.prepare_snapshot(db, start, now, cells_since=cells_since, reserve_since=reserve_since)
    frozen = copy.deepcopy(prepared)
    actual = reports(db, start, now, cells_since, reserve_since, demand, exposure, prepared)
    assert {key: canonical(value) for key, value in actual.items()} == {
        key: canonical(value) for key, value in expected.items()}
    assert fit_calls == [(start, now), (reserve_since, now)]
    assert reads == [(min(start, cells_since, reserve_since), now)]
    assert prepared == frozen
    assert all("api" not in r and "cost" not in r for r in prepared["long"]["raw"])
    assert all("api" not in r for run in prepared["long"]["raw_runs"] for r in run["members"])
    assert any(r["role"] == "Conductor" and r["timestamp"] < telemetry.PRELOAD_REWRITE_AT
               for run in prepared["long"]["runs"] for r in run["members"])
    assert not any(r["role"] == "Conductor" and r["timestamp"] < telemetry.PRELOAD_REWRITE_AT
                   for run in prepared["long"]["rate_runs"] for r in run["members"])
    recent = next(r for r in prepared["reserve"]["calls"] if r["provider"] == "anthropic")
    assert recent["cost"] == recent["api"] * .2
    old = next(r for r in prepared["long"]["calls"] if r["id"] == recent["id"])
    assert old["cost"] == old["api"] * .05


def test_p2_wide_read_keeps_call_local_tap_resolution(db, monkeypatch):
    now = telemetry.PRELOAD_REWRITE_AT + DAY
    start = now - 14 * DAY
    session(db, "tap", level="max")
    call(db, "tap", start - DAY, index=0, level="default")
    call(db, "tap", start + DAY, index=1, level="default")
    # Exact payloads are tied to their own call, never pooled across a wide read.
    for index, effort in ((0, "high"), (1, "low")):
        db.execute("INSERT INTO tap_observations (id, matched_call, payload) VALUES (?, ?, ?)",
                   (f"tap-{index}", f"tap:{index}", json.dumps({"reasoning": {"effort": effort}})))
    monkeypatch.setattr(telemetry, "quota_fits", lambda *_: [])
    prepared = telemetry.prepare_snapshot(db, start, now, cells_since=start - 2 * DAY,
                                           reserve_since=now - 7 * DAY)
    assert [r["level"] for r in prepared["long"]["raw"]] == ["low"]
    assert [r["level"] for r in prepared["priced_cells"]] == ["high", "low"]
    assert canonical(prepared["long"]["raw"]) == canonical(telemetry._rows(db, start, now))


@pytest.mark.parametrize("offset", [0, 1])
def test_p2_overlap_window_keeps_existing_invalid_bound_error(db, monkeypatch, offset):
    now = telemetry.PRELOAD_REWRITE_AT + DAY
    monkeypatch.setattr(telemetry, "quota_fits", lambda *_: [])
    with pytest.raises(ValueError, match="The start of the window must precede its end"):
        telemetry._rows(db, now + offset, now)
    with pytest.raises(ValueError, match="The start of the window must precede its end"):
        telemetry.prepare_snapshot(db, now - 14 * DAY, now, cells_since=now + offset,
                                   reserve_since=now - 7 * DAY)
