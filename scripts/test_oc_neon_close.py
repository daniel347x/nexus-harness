"""oc.sh neon_close: the candidate filter (no live owner, no live waiter, settled), the never-close classes, the
stored census and the close loop's stops."""
import pytest

import oc_neon_close as nc

NOW = 1_800_000_000.0
HOUR = 3600.0
DONE = {"PROG01": "done"}


def card(eid="agy-00000000-0000-4000-8000-000000000001", *, role="worker", labels=None, program="[ap:PROG01]",
         socket="[ap:SOCK01]", input_h=5.0, phase="done", occupied=False, owner="owned", state="ready", generation=1):
    return {"execution_id": eid, "id": eid, "role": role, "labels": {"kind": "seat"} if labels is None else labels,
            "program": program, "socket": socket, "last_input_at": NOW - input_h * HOUR,
            "last_input_uuid": "11111111-1111-4111-8111-111111111111", "created": NOW - 40 * HOUR,
            "updated_at": NOW - 60, "phase": phase, "occupied": occupied, "owner": owner, "state": state,
            "generation": generation, "agent": "quick-gemini"}


def facts(**changes):
    waiters = {"targets": {}, "sockets": {}, "conductor_waits": set(), "dan_waits": set(), "busy": {}}
    waiters.update({k: v for k, v in changes.items() if k in waiters})
    return {"waiters": waiters, "processes": changes.get("processes", []), "problem": None}


def verdict(c, programs=DONE, ended_h=4.0, pipe_ids=(), **fact_changes):
    ended = nc.PENDING if ended_h is nc.PENDING else (None if ended_h is None else NOW - ended_h * HOUR)
    return nc.classify(c, now=NOW, programs=programs, facts=facts(**fact_changes), pipe_ids=pipe_ids, ended_at=ended)


@pytest.mark.parametrize("c, why", [
    (card(role="Manager", labels={}), "a Manager"),
    (card(labels={"lifetime_class": "manager"}), "a Manager"),
    (card(labels={"standing_role": "allocator", "result_required": "false"}), "a standing seat"),
    (card(labels={"kind": "warm"}), "a parked warm base"),
    (card(labels={"lifetime_class": "base", "kind": "seat"}), "a parked warm base"),
    (card(labels={}), "no lifetime class or kind stamped"),
])
def test_never_close_classes_even_in_a_sealed_program(c, why):
    row = verdict(c, programs={"PROG01": "sealed"})
    assert row["verdict"] == "skip" and row["reason"].startswith(why)


@pytest.mark.parametrize("labels", [{"standing_role": "conductor", "result_required": "false"}, {"kind": "conductor"},
                                    {"kind": "fork", "launcher": "oc_seat.fork_self_conductor"}])
@pytest.mark.parametrize("state", ["running", "halted", "no card", "unknown", None])
def test_a_conductor_of_a_program_not_done_or_sealed_is_a_live_owner(labels, state):
    row = verdict(card(labels=labels, input_h=40), programs={"PROG01": state} if state else {})
    assert row["verdict"] == "skip" and row["reason"].startswith("a Conductor of a program is")
    assert row["reason"].endswith("not done or sealed: a live owner")


@pytest.mark.parametrize("state", ["running", "halted", "no card", "unknown"])
def test_a_finished_job_of_a_live_program_is_held_however_idle(state):
    row = verdict(card(input_h=40), programs={"PROG01": state}, ended_h=39)
    assert row["verdict"] == "skip" and row["reason"] == f"its program is {state}, not done or sealed: a live owner"


def test_a_session_with_no_program_has_no_known_owner():
    row = verdict(card(program=None, input_h=40), programs={})
    assert row["reason"] == "no program recorded: its owner cannot be established"


@pytest.mark.parametrize("state", ["done", "sealed"])
@pytest.mark.parametrize("labels", [{"kind": "seat"}, {"kind": "helper"}, {"kind": "fork"},
                                    {"lifetime_class": "job"}, {"standing_role": "conductor"}])
def test_a_settled_session_of_a_done_or_sealed_program_is_eligible(state, labels):
    row = verdict(card(labels=labels), programs={"PROG01": state})
    assert row["verdict"] == "close" and row["reason"] == f"program {state}; last turn ended 4.0 h ago"


@pytest.mark.parametrize("changes, why", [
    ({"phase": "running"}, "phase running, not done"),
    ({"phase": "attention"}, "phase attention, not done"),
    ({"phase": "unknown"}, "phase unknown, not done"),
    ({"state": "closing"}, "native state closing, not ready"),
    ({"occupied": True}, "turn, inputs, tasks or wake not positively empty"),
    ({"occupied": None}, "turn, inputs, tasks or wake not positively empty"),
])
def test_only_a_session_settled_now_is_eligible(changes, why):
    row = verdict(card(**changes))
    assert row["verdict"] == "skip" and row["reason"].startswith(why)


EID = "agy-00000000-0000-4000-8000-000000000001"


@pytest.mark.parametrize("fact_changes, why", [
    ({"targets": {EID: "manager"}}, "a live manager watch waits on it"),
    ({"targets": {EID: "conductor:[ap:PROG01]"}}, "a live conductor:[ap:PROG01] watch waits on it"),
    ({"sockets": {"SOCK01": "a live Switchboard commitment"}}, "a live Switchboard commitment on its socket"),
    ({"busy": {"SOCK01": ["cc-22222222-2222-4222-8222-222222222222"]}}, "another session is busy on its socket"),
    ({"dan_waits": {"PROG01"}}, "Dan's wait mark stands on its program"),
    ({"processes": [f"bash oc_seat.sh wait {EID} --max 540"]}, "a running process names it"),
    ({"processes": ["python3 oc_seat.py wait --socket [ap:SOCK01]"]}, "a running process names it"),
])
def test_a_live_waiter_holds_the_session(fact_changes, why):
    row = verdict(card(), **fact_changes)
    assert row["verdict"] == "skip" and row["reason"].startswith(why)


def test_its_own_busy_index_row_or_another_programs_watch_does_not_hold_it():
    assert verdict(card(), busy={"SOCK01": [EID]}, targets={"agy-other": "manager"})["verdict"] == "close"


def test_a_conductors_own_armed_waits_hold_it_but_not_its_jobs():
    assert verdict(card(labels={"standing_role": "conductor"}), conductor_waits={"PROG01"})["reason"] == \
        "a Conductor with armed waits of its own"
    assert verdict(card(), conductor_waits={"PROG01"})["verdict"] == "close"


def test_unknown_waiter_facts_close_nothing():
    row = nc.classify(card(), now=NOW, programs=DONE, ended_at=NOW - 4 * HOUR,
                      facts={"waiters": None, "processes": [], "problem": "engine store unreadable (x)"})
    assert row["verdict"] == "skip" and row["reason"].startswith("waiter facts unknown (engine store unreadable")


def test_the_last_turn_must_have_ended_a_job_grace_ago():
    assert verdict(card(), ended_h=nc.PENDING)["verdict"] == "pending"
    assert verdict(card(), ended_h=None)["reason"] == "no recorded response to its last input"
    assert verdict(card(), ended_h=0.2)["reason"] == "its last turn ended 12.0 min ago (< 15 min job grace)"
    assert verdict(card(), ended_h=0.3)["verdict"] == "close"


def test_owners_the_host_does_not_hold_are_listed_apart():
    pipe = card(owner="unknown")
    assert verdict(pipe, pipe_ids={pipe["execution_id"]})["verdict"] == "unattached"
    assert "legacy pipe transport" in verdict(pipe, pipe_ids={pipe["execution_id"]})["reason"]
    assert verdict(card(owner="unknown"))["reason"].startswith("owner unknown: not attached")
    assert verdict(card(owner="gone"))["verdict"] == "gone"
    owned = card()   # a pipe id resumed since the host started is owned again: judged like any other
    assert verdict(owned, pipe_ids={owned["execution_id"]})["verdict"] == "close"


def test_stored_waiters_read_the_engine_store(tmp_path):
    import sqlite3
    path = tmp_path / "engine.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL);
        CREATE TABLE sb_watches(target TEXT, socket TEXT, program TEXT, owner TEXT, state TEXT);
        CREATE TABLE sb_commitments(socket TEXT, state TEXT);
        CREATE TABLE seats_waits(program TEXT, cleared_at REAL);
        CREATE TABLE meta_sessions(id TEXT, socket TEXT, busy INTEGER);
        INSERT INTO sb_watches VALUES ('agy-a', NULL, '[ap:PROG01]', 'manager', 'rang'),
            ('agy-b', NULL, '[ap:PROG02]', 'conductor:[ap:PROG02]', 'open'), ('agy-c', NULL, NULL, 'manager', 'closed');
        INSERT INTO sb_commitments VALUES ('SOCK01', 'armed'), ('SOCK02', 'fired');
        INSERT INTO seats_waits VALUES ('[ap:PROG03]', NULL), ('[ap:PROG04]', 5.0);
        INSERT INTO meta_sessions VALUES ('cc-x', 'SOCK05', 1), ('cc-y', 'SOCK06', 0);
    """)
    db.commit()
    db.close()
    found, problem = nc.stored_waiters(path)
    assert problem is None
    assert found["targets"] == {"agy-a": "manager", "agy-b": "conductor:[ap:PROG02]"}
    assert found["sockets"] == {"SOCK01": "a live Switchboard commitment"}
    assert found["conductor_waits"] == {"PROG02"} and found["dan_waits"] == {"PROG03"}
    assert found["busy"] == {"SOCK05": ["cc-x"]}
    assert nc.stored_waiters(tmp_path / "missing.sqlite3")[0] is None


class FakeHost:
    health = {"antigravity_operations": ["changes", "select", "receipt", "close"]}

    def __init__(self, pages=(), lags=(100.0,), fresh=None, close_answer=None, responded_h=4.0):
        self.calls, self.pages, self.lags, self.responded_h = [], list(pages), list(lags), responded_h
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
        if op == "receipt":
            return {"responded": True, "response_at": NOW - self.responded_h * HOUR}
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
    assert {(m, p.get("operation")) for m, p in host.calls} == {("antigravity", "changes")}
    assert [p["since"] for _, p in host.calls] == [0, 10, 20] and {p["limit"] for _, p in host.calls} == {10}
    assert sleeps == [nc.PAGE_PAUSE] * 2


def test_census_stops_on_a_stuck_cursor():
    page = {"version": 5, "has_more": True, "rows": []}
    with pytest.raises(nc.Stop):
        nc.census(FakeHost([page, dict(page)]), Log(), sleep=lambda s: None)


def test_judge_reads_a_receipt_only_for_an_otherwise_eligible_session():
    host = FakeHost()
    rows = nc.judge(host, [card("agy-a"), card("agy-b", phase="running")], Log(), now=NOW, programs=DONE,
                    facts=facts(), pipe_ids=(), grace_minutes=15, lag_stop_ms=2000, sleep=lambda s: None)
    assert [r["verdict"] for r in rows] == ["close", "skip"]
    assert [p["execution_id"] for m, p in host.calls if p.get("operation") == "receipt"] == ["agy-a"]


def eligible(n):
    return [verdict(card(f"agy-00000000-0000-4000-8000-{i:012d}")) for i in range(n)]


def test_close_loop_is_idle_guarded_paced_and_checks_the_loop_after_the_first_ten():
    batch = eligible(15)
    assert {r["verdict"] for r in batch} == {"close"}
    host, sleeps = FakeHost(lags=(2500.0,)), []   # the health read after the first ten finds the loop lagging
    outcomes, stop = nc.close_all(host, batch, Log(), programs=DONE, pipe_ids=(), now=lambda: NOW,
                                  sleep=sleeps.append, facts=facts)
    closes = [p for m, p in host.calls if p.get("operation") == "close"]
    assert len(closes) == 10 and all(p["only_if_idle"] is True and p["force"] is False and p["generation"] == 1
                                     for p in closes)
    assert [o["outcome"] for o in outcomes] == ["closed"] * 10
    assert stop and "loop lag 2500 ms" in stop and "after 10 closes" in stop
    assert sleeps == [nc.GAP_SECONDS] * 10
    assert [m for m, _ in host.calls].count("health") == 1


def test_close_loop_rechecks_each_session_and_skips_one_that_moved():
    batch = eligible(3)
    moved, watched = batch[0]["execution_id"], batch[1]["execution_id"]
    host = FakeHost(fresh=lambda eid: card(eid, phase="running") if eid == moved else card(eid))
    outcomes, stop = nc.close_all(host, batch, Log(), programs=DONE, pipe_ids=(), now=lambda: NOW,
                                  sleep=lambda s: None, facts=lambda: facts(targets={watched: "manager"}))
    assert stop is None
    assert [o["outcome"] for o in outcomes] == ["skipped", "skipped", "closed"]
    assert "phase running" in outcomes[0]["detail"] and "watch waits on it" in outcomes[1]["detail"]
    assert [p["execution_id"] for m, p in host.calls if p.get("operation") == "close"] == [batch[2]["execution_id"]]


def test_close_loop_stops_after_a_timed_out_close():
    host = FakeHost(close_answer={"closed": False, "timed_out": True, "owner": "owned"})
    outcomes, stop = nc.close_all(host, eligible(3), Log(), programs=DONE, pipe_ids=(), now=lambda: NOW,
                                  sleep=lambda s: None, facts=facts)
    assert [o["outcome"] for o in outcomes] == ["timed_out"] and "timed_out" in stop


def test_dry_run_prints_concise_census_eligible_only_and_cap_line(tmp_path, monkeypatch, capsys):
    """Default dry run omits attributed native PIDs and skipped/closed rows behind cap_line; --all restores them."""
    e_close = "agy-11111111-0000-4000-8000-000000000001"
    e_skip = "agy-22222222-0000-4000-8000-000000000002"
    e_gone = "agy-33333333-0000-4000-8000-000000000003"
    page = {"version": 3, "has_more": False, "rows": [
        card(e_close, program="[ap:PROG01]"),
        card(e_skip, program="[ap:PROG02]", phase="running"),
        card(e_gone, program="[ap:PROG01]", owner="gone"),
    ]}

    def make_host():
        return FakeHost(pages=[dict(page)], lags=(120.0, 140.0, 150.0))

    monkeypatch.setattr(nc, "STATE_DIR", tmp_path / "dry1")
    monkeypatch.setattr(nc.oc_agy, "connect", lambda wait=False: make_host())
    monkeypatch.setattr(nc.oc_agy, "supports_operation", lambda host, op: True)
    monkeypatch.setattr(nc, "program_states", lambda cores: ({"PROG01": "done", "PROG02": "running"}, []))
    monkeypatch.setattr(nc, "local_facts", lambda: facts())
    monkeypatch.setattr(nc, "quiescence", lambda **kw: {
        "hostOpen": 2, "nativeProcesses": 5, "programless": 0, "standing": 0, "quiet": False,
        "processes": [
            {"pid": 1001, "execution_id": e_close},
            {"pid": 1002, "execution_id": e_close},
            {"pid": 1003, "execution_id": e_skip},
            {"pid": 1004, "execution_id": e_skip},
            {"pid": 9999, "execution_id": None},
        ],
        "hostSessions": [], "errors": [],
    })
    monkeypatch.setattr(nc.time, "time", lambda: NOW)

    assert nc.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Neon census: host open 2 (eligible 1 · skipped 1 · not attached 0 · closed 1) "
                          "· native agy PIDs 5")
    assert "native PID 1001" not in out and "native PID 1003" not in out
    assert "⚠️ unattributed native agy PIDs (1): 9999" in out
    assert "Eligible to close (1):" in out and "agy-11111111" in out
    assert "agy-22222222" not in out and "agy-33333333" not in out
    assert "Skips by reason:" in out
    assert "+2 more skipped/closed · --all" in out
    assert "Skipped (1):" not in out and "Already closed (1):" not in out
    assert "Dry run: nothing closed · log " in out

    monkeypatch.setattr(nc, "STATE_DIR", tmp_path / "dry2")
    assert nc.main(["--all"]) == 0
    out_all = capsys.readouterr().out
    assert "Skipped (1):" in out_all and "agy-22222222" in out_all
    assert "Already closed (1):" in out_all and "agy-33333333" in out_all
    assert "+2 more skipped/closed" not in out_all
