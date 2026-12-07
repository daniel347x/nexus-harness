"""oc.sh neon_close: the candidate filter, the never-close classes, the stored census and the close loop's stops."""
import pytest

import oc_neon_close as nc

NOW = 1_800_000_000.0
HOUR = 3600.0


def card(eid="agy-00000000-0000-4000-8000-000000000001", *, role="worker", labels=None, program="[ap:PROG01]",
         idle_h=5.0, quiet_m=60.0, phase="done", occupied=False, owner="owned", state="ready", generation=1):
    return {"execution_id": eid, "id": eid, "role": role, "labels": {"kind": "seat"} if labels is None else labels,
            "program": program, "last_input_at": NOW - idle_h * HOUR, "created": NOW - 40 * HOUR,
            "updated_at": NOW - quiet_m * 60, "phase": phase, "occupied": occupied, "owner": owner, "state": state,
            "generation": generation, "agent": "quick-gemini"}


def verdict(c, programs=None, pipe_ids=()):
    return nc.classify(c, now=NOW, programs={"PROG01": "running"} if programs is None else programs,
                       pipe_ids=pipe_ids)


@pytest.mark.parametrize("c, why", [
    (card(role="Manager", labels={}), "a Manager"),
    (card(labels={"lifetime_class": "manager"}), "a Manager"),
    (card(labels={"standing_role": "conductor", "result_required": "false"}), "a Conductor of a program"),
    (card(labels={"kind": "conductor"}), "a Conductor of a program"),
    (card(labels={"kind": "fork", "launcher": "oc_seat.fork_self_conductor"}), "a Conductor of a program"),
    (card(labels={"standing_role": "allocator", "result_required": "false"}), "a standing seat"),
    (card(labels={"kind": "warm"}), "a parked warm base"),
    (card(labels={"lifetime_class": "base", "kind": "seat"}), "a parked warm base"),
    (card(labels={}), "no lifetime class or kind stamped"),
])
def test_never_close_classes_even_idle_and_settled(c, why):
    c["last_input_at"] = NOW - 40 * HOUR
    row = verdict(c)
    assert row["verdict"] == "skip" and row["reason"].startswith(why)


def test_a_manager_stays_held_even_when_its_program_is_sealed():
    assert verdict(card(role="Manager", labels={}), programs={"PROG01": "sealed"})["verdict"] == "skip"


@pytest.mark.parametrize("state", ["done", "sealed"])
def test_a_conductor_of_a_done_or_sealed_program_is_eligible(state):
    row = verdict(card(labels={"standing_role": "conductor"}, idle_h=0.5), programs={"PROG01": state})
    assert (row["verdict"], row["reason"]) == ("close", f"program {state}")


def test_a_conductor_with_no_program_card_is_held():
    row = verdict(card(labels={"standing_role": "conductor"}, idle_h=30), programs={"PROG01": "no card"})
    assert row["verdict"] == "skip" and "not done or sealed (no card)" in row["reason"]


@pytest.mark.parametrize("kind", ["seat", "helper", "fork"])
def test_a_finished_job_idle_three_hours_is_eligible(kind):
    row = verdict(card(labels={"kind": kind}, idle_h=3.5))
    assert row["verdict"] == "close" and row["reason"] == "finished job, idle 3.5 h"
    assert row["class"] == "job" and row["program"] == "[ap:PROG01]"


def test_a_recent_job_waits_unless_its_program_is_over():
    assert verdict(card(idle_h=2.5))["reason"] == "last input 2.5 h ago (< 3 h)"
    assert verdict(card(idle_h=2.5), programs={"PROG01": "done"})["verdict"] == "close"
    assert verdict(card(idle_h=2.5, program=None, labels={"lifetime_class": "job"}), programs={})["verdict"] == "skip"


@pytest.mark.parametrize("changes, why", [
    ({"phase": "running"}, "phase running, not done"),
    ({"phase": "attention"}, "phase attention, not done"),
    ({"phase": "unknown"}, "phase unknown, not done"),
    ({"state": "closing"}, "native state closing, not ready"),
    ({"occupied": True}, "turn, inputs, tasks or wake not positively empty"),
    ({"occupied": None}, "turn, inputs, tasks or wake not positively empty"),
    ({"quiet_m": 5.0}, "record written 5.0 min ago"),
])
def test_only_a_session_settled_now_is_eligible(changes, why):
    row = verdict(card(**{"idle_h": 30.0, **changes}), programs={"PROG01": "sealed"})
    assert row["verdict"] == "skip" and row["reason"].startswith(why)


def test_owners_the_host_does_not_hold_are_listed_apart():
    pipe = card(owner="unknown")
    assert verdict(pipe, pipe_ids={pipe["execution_id"]})["verdict"] == "unattached"
    assert "legacy pipe transport" in verdict(pipe, pipe_ids={pipe["execution_id"]})["reason"]
    assert verdict(card(owner="unknown"))["reason"].startswith("owner unknown: not attached")
    assert verdict(card(owner="gone"))["verdict"] == "gone"
    # a pipe id resumed since the host started is owned again: judged like any other
    owned = card(idle_h=5)
    assert verdict(owned, pipe_ids={owned["execution_id"]})["verdict"] == "close"


class FakeHost:
    def __init__(self, pages=(), lags=(100.0,), fresh=None, close_answer=None):
        self.calls, self.pages, self.lags = [], list(pages), list(lags)
        self.fresh, self.close_answer = fresh, close_answer or {"closed": True, "timed_out": False, "owner": "gone"}

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "health":
            lag = self.lags.pop(0) if len(self.lags) > 1 else self.lags[0]
            return {"protocol_version": 1, "load": {"loop_lag_ms_max_60s": lag}}
        assert method == "antigravity"
        op = params["operation"]
        if op == "changes":
            return self.pages.pop(0)
        if op == "select":
            assert params["by"] == "execution_id"
            return {"rows": [self.fresh(params["value"]) if self.fresh else card(params["value"])]}
        if op == "close":
            return {**self.close_answer, "execution_id": params["execution_id"]}
        raise AssertionError(f"neon_close must never call {op}")


class Log:
    def __init__(self):
        self.events = []

    def write(self, event, **fields):
        self.events.append((event, fields))


def test_census_walks_only_the_stored_paged_feed():
    ids = [f"agy-00000000-0000-4000-8000-{n:012d}" for n in range(25)]
    pages = [{"version": 10 * (i + 1), "has_more": i < 2, "rows": [card(e) for e in ids[10 * i:10 * (i + 1)]]}
             for i in range(3)]
    pages[2]["rows"].append(card(ids[0], phase="running"))   # a later version of an earlier card wins
    host, sleeps = FakeHost(pages), []
    cards = nc.census(host, Log(), page_size=10, sleep=sleeps.append)
    assert len(cards) == 25 and cards[ids[0]]["phase"] == "running"
    ops = [(m, p.get("operation")) for m, p in host.calls]
    assert set(ops) == {("antigravity", "changes")}
    assert [p["since"] for _, p in host.calls] == [0, 10, 20] and {p["limit"] for _, p in host.calls} == {10}
    assert sleeps == [nc.PAGE_PAUSE] * 2


def test_census_stops_on_a_stuck_cursor():
    page = {"version": 5, "has_more": True, "rows": []}
    with pytest.raises(nc.Stop):
        nc.census(FakeHost([page, dict(page)]), Log(), sleep=lambda s: None)


def rows(n):
    ids = [f"agy-00000000-0000-4000-8000-{i:012d}" for i in range(n)]
    return [verdict(card(e)) for e in ids]


def test_close_loop_is_idle_guarded_paced_and_stops_on_loop_lag():
    batch = rows(15)
    assert {r["verdict"] for r in batch} == {"close"}
    host, sleeps = FakeHost(lags=(2500.0,)), []   # the health read after ten closes finds the loop lagging
    outcomes, stop = nc.close_all(host, batch, Log(), programs={"PROG01": "running"}, pipe_ids=(),
                                  now=lambda: NOW, sleep=sleeps.append)
    closes = [p for m, p in host.calls if p.get("operation") == "close"]
    assert len(closes) == 10 and all(p["only_if_idle"] is True and p["force"] is False and p["generation"] == 1
                                          for p in closes)
    assert [o["outcome"] for o in outcomes] == ["closed"] * 10
    assert stop and "loop lag 2500 ms" in stop
    assert sleeps == [nc.GAP_SECONDS] * 10
    assert [m for m, _ in host.calls].count("health") == 1


def test_close_loop_rechecks_each_session_and_skips_one_that_moved():
    batch = rows(2)
    moved = batch[0]["execution_id"]
    host = FakeHost(fresh=lambda eid: card(eid, phase="running") if eid == moved else card(eid))
    outcomes, stop = nc.close_all(host, batch, Log(), programs={"PROG01": "running"}, pipe_ids=(),
                                  now=lambda: NOW, sleep=lambda s: None)
    assert stop is None
    assert [o["outcome"] for o in outcomes] == ["skipped", "closed"]
    assert "phase running" in outcomes[0]["detail"]
    assert [p["execution_id"] for m, p in host.calls if p.get("operation") == "close"] == [batch[1]["execution_id"]]


def test_close_loop_stops_after_a_timed_out_close():
    host = FakeHost(close_answer={"closed": False, "timed_out": True, "owner": "owned"})
    outcomes, stop = nc.close_all(host, rows(3), Log(), programs={"PROG01": "running"}, pipe_ids=(),
                                  now=lambda: NOW, sleep=lambda s: None)
    assert [o["outcome"] for o in outcomes] == ["timed_out"] and "timed_out" in stop
