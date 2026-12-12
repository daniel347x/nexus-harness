"""G1 contract checks. External commands are recorded, never really invoked."""
import copy
import importlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import types
from unittest.mock import patch as mock_patch

import pytest

import oc_allocator
import oc_allocator_loop as loop

from engine.alloc import Allocator
from fixtures.w1_fixtures import T0, make_card1, make_meta_store


FIXTURE = Path(__file__).parent / "fixtures" / "allocator" / "loop" / "look.json"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    def forbidden(*args, **kwargs):
        raise AssertionError(f"unexpected real external call: {args}")
    monkeypatch.setattr(loop, "_launch", forbidden)
    monkeypatch.setattr(loop.subprocess, "run", forbidden)
    # A live start or login switch runs its child through subprocess.Popen; route it through the
    # test's own fake launcher (and fail loudly when a test installed none).
    def spawn_child(command, **kwargs):
        assert kwargs.get("start_new_session") is True
        return Spawned(command, loop._launch(list(command[2:]), ""))
    monkeypatch.setattr(loop.subprocess, "Popen", spawn_child)
    # The allocator's steer commits go through the mailbox, which fails closed until cutover says live.
    from engine.alloc import Allocator
    from engine.msg import Mail
    from engine.store import Store
    with Store.open() as store:
        Allocator(store)
        Mail.ensure(store)
        with store.write("msg") as tx:
            tx.execute("INSERT INTO msg_counters(key,value,text_value,updated_at) "
                       "VALUES ('cutover_state',1,'live',0) ON CONFLICT(key) DO UPDATE SET "
                       "value=1,text_value='live',updated_at=excluded.updated_at")
    actual = importlib.import_module
    monkeypatch.setattr(importlib, "import_module", lambda name: types.SimpleNamespace(
        solve=lambda *a, **kw: {"status": "no_solver"}) if name == "oc_allocator_plan" else actual(name))


def typed_prices(value):
    """A fixture's text 'seat|ladder' price keys as the typed pair the store and solver use."""
    if isinstance(value, dict):
        return {(tuple(key.split("|", 1)) if isinstance(key, str) and "|" in key else key): typed_prices(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [typed_prices(item) for item in value]
    return value


@pytest.fixture
def fixture():
    return typed_prices(json.loads(FIXTURE.read_text().replace("[ap:EXAMPLE]", "[ap:EXAMPL]")))


def observing(f, program, *, seat_role="implementer", **extra):
    """This look observes a live session for `program`: a saved state alone never reads as running."""
    sessions = f.setdefault("running", {}).setdefault("sessions", [])
    if not any(isinstance(row, dict) and row.get("program") == program for row in sessions):
        sessions.append({"sid": f"ses_observed{len(sessions)}", "program": program,
                         "seat_role": seat_role, **extra})
    return f["running"]


def new_state(**extra):
    """One in-memory loop state with the spend cursor every look checkpoint reads."""
    state = loop.initial_state()
    state.update(spend_cursor={"at": None, "started_at": None, "seen": {}})
    state.update(extra)
    return state


def seeded(f, *, running=False):
    """A saved program state; a running one is observed by this look, never only declared by its state."""
    state = new_state()
    state["programs"]["[ap:EXAMPL]"] = {
        "state": "running" if running else "queued", "lines": 1 if running else 0,
        "seats": {}, "audit_level": "standard", "since": f["now"] - 86400}
    state["pools"] = {w["account"]: {"unfilled_looks": 1} for w in f["windows"]}
    if running:
        observing(f, "[ap:EXAMPL]")
    return state


def problem(f, state=None):
    state = state if state is not None else seeded(f)
    p = loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])
    loop.apply_rules(p, state)
    return p, state


def prime_notice_observation(record, state, history=()):
    """Delivery fixtures start after settlement, including two-hour overrun recovery."""
    for action in history:
        if action["kind"] == "manager_notice":
            loop.remember_manager_notice(state, action)
    last = state.get("last_manager_notice") or {}
    old = last.get("recommendations") or {} if isinstance(last, dict) else {}
    current = record.get("manager_recommendations") or {}
    state["manager_notice_candidates"] = {
        "schema": "allocator-manager-candidates/1", "look": record["look"] - 900,
        "items": {key: {"signature": copy.deepcopy((current.get(key) or {}).get("signature")), "count": 1,
                        "since": record["look"] - (7200 if key not in current and
                                                  old[key].get("kind") == "overhead_notice" else 900)}
                  for key in current.keys() | old.keys()
                  if (current.get(key) or {}).get("signature") != (old.get(key) or {}).get("signature")}}


def flush_settled_notices(record, path, state, history=(), **kwargs):
    prime_notice_observation(record, state, history)
    return loop.flush_manager_notices(record, path, state, history, **kwargs)


def seed_queue_rows(f, state=None):
    """Give every fixture program the committed queue row a look's version witnesses read."""
    from engine.alloc import Allocator
    from engine.store import Store
    with Store.open() as store:
        writer = Allocator(store)
        existing = {row["queue_key"] for row in store.read("SELECT queue_key FROM alloc_queue")}
        for p in (f or {}).get("programs", {}).get("programs") or []:
            key = p.get("key")
            if not p.get("program"):
                key = "queue:" + loop.digest({"words": p.get("words"), "start": p.get("start")})
            if not key or key in existing:
                continue
            program = p.get("program")
            if program and not (len(program) == 11 and program.startswith("[ap:")):
                continue   # a fixture handle outside the store's vocabulary cannot be a queue row
            row = {"queue_key": key, "words": p.get("words") or key,
                   "class": p.get("class") if p.get("class") in ("critical", "important", "background")
                   else "important",
                   "source": "dan", "start_cmd_json": [], "start": list(p.get("start") or [])}
            lines = p.get("hold_lines")
            if lines is None:
                lines = (p.get("rule") or {}).get("lines")
            if isinstance(lines, int) and not isinstance(lines, bool) and lines >= 0:
                row["lines_fixed"] = lines
            if program:
                row["program"] = program
            writer.create_queue_entry(row=row)
            existing.add(key)


def save_look(directory, record, *, look_id="look:fixture"):
    """Register one look record as the store's committed look, exactly as perform_look's final commit does."""
    import hashlib
    from engine.alloc import Allocator
    from engine.store import Store
    path = Path(directory) / "looks" / (look_id.replace(":", "-") + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(loop.canonical(record))
    with Store.open() as store:
        writer = Allocator(store)
        with store.write("alloc") as tx:
            tx.execute("DELETE FROM alloc_artifacts WHERE look_id=? AND artifact_kind='look_snapshot'",
                       (look_id,))
        writer.register_artifact(artifact_id=f"look_snapshot:{look_id}", look_id=look_id,
                                 artifact_kind="look_snapshot", path=str(path),
                                 sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                 size_bytes=path.stat().st_size)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET last_look_id=?, look_at=? WHERE scope='*'",
                       (look_id, record.get("look") or 0))
    return path


class Spawned:
    """One three-phase child stand-in: a real pid for proc_witness, the test's own launcher result."""

    def __init__(self, command, result):
        self.command, self.pid, self.returncode = command, os.getpid(), None
        self._result = result

    def poll(self):
        return self.returncode if self.returncode is not None else self._result.get("exit_code")

    def communicate(self, timeout=None):
        self.returncode = self._result.get("exit_code")
        return self._result.get("stdout") or "", self._result.get("stderr") or ""

    def kill(self):
        self.returncode = -9


def spawn(monkeypatch, invoke):
    """Route the live external effect's Popen through the same fake launcher the test already uses."""
    def popen(command, **kwargs):
        assert kwargs.get("start_new_session") is True
        try:
            result = invoke(list(command[2:]), "")
        except OSError as error:
            result = {"exit_code": None, "stdout": "", "stderr": "", "error": str(error)}
        return Spawned(command, result)
    monkeypatch.setattr(loop.subprocess, "Popen", popen)


def run_fixture(f, tmp_path, *, state=None, notices_settled=True, **kwargs):
    """Most tests isolate allocation or delivery after notice eligibility has settled."""
    seed_queue_rows(f)
    saved = state if state is not None else seeded(f)
    if not notices_settled:
        return loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                 saved, tmp_path, f["now"], **kwargs)
    flush = loop.flush_manager_notices
    def settled(record, path, current_state, history=(), **options):
        prime_notice_observation(record, current_state, history)
        return flush(record, path, current_state, history, **options)
    with mock_patch.object(loop, "flush_manager_notices", settled):
        return loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                 saved, tmp_path, f["now"], **kwargs)


def free_preferred(f):
    f["windows"][0]["used"] = 0
    f["windows"][0]["pace"]["projected_percent_at_reset"] = {"h1": 50, "h6": 50, "h24": 50}
    return f


def test_fix21_look_preserves_observed_counts_through_record_view(fixture, tmp_path, monkeypatch):
    """The same captured zero/zero/one survives a save, reload and later live counts."""
    import oc_allocator_cockpit as cockpit
    observed = json.loads((FIXTURE.parent.parent / "cockpit" / "row49-observations.json").read_text())
    f = free_preferred(fixture)
    template = copy.deepcopy(f["programs"]["programs"][0])
    prices = copy.deepcopy(f["prices"]["programs"]["[ap:EXAMPL]"])
    f["programs"]["programs"], f["prices"]["programs"] = [], {}
    f["running"]["sessions"] = []
    state, counts = new_state(), {}
    for example in observed["programs"]:
        key = example["key"]
        program = copy.deepcopy(template)
        program.update(key=key, program=key, words=example["words"], start=None,
                       queue_place=len(f["programs"]["programs"]) + 1)
        f["programs"]["programs"].append(program)
        f["prices"]["programs"][key] = copy.deepcopy(prices)
        state["programs"][key] = {"state": "running", "lines": example["cap"],
                                  "seats": {}, "audit_level": "standard", "since": f["now"] - 86400}
        counts[key] = {"lines": example["observed_lines"]}
    def proposed(problem, last, **kwargs):
        answer = loop.greedy_fill(problem)
        for row, example in zip(answer["programs"], observed["programs"]):
            row.update(state="running", lines=example["proposed_lines"], wait=None,
                       seats={}, role_seats={}, why="The fixture preserves the chosen cap.")
        return answer
    monkeypatch.setattr(loop, "decide", proposed)
    record, saved, direct = run_fixture(f, tmp_path, state=state, counts=counts)
    reloaded = json.loads((tmp_path / saved["last_allocation"]).read_text())
    assert [p["current"].get("observed_lines") for p in reloaded["problem"]["programs"]] == [0, 0, 1]
    assert [p["current"]["lines"] for p in reloaded["problem"]["programs"]] == [3, 2, 3]
    before_record, before_notice = copy.deepcopy(reloaded), {
        key: copy.deepcopy(value) for key, value in saved.items() if "notice" in key}
    later = copy.deepcopy(saved)
    for p in later["programs"].values():
        p.update(lines=9, observed_lines=9)
    status = cockpit.render(cockpit._record_view(reloaded, reloaded["allocation"]),
                            later, reloaded["programs"])
    names = [p["words"] + " · " for p in observed["programs"]]
    assert [line for line in direct.splitlines() if line.startswith(tuple(names))] == [
        line for line in status.splitlines() if line.startswith(tuple(names))]
    assert direct.splitlines()[-1] == status.splitlines()[-1]
    assert "I would run seat allocator at 3 lines instead of 0 lines." in status
    assert "I would run daemon fixes at 1 line instead of 0 lines." in status
    assert "I would run conversation view at 2 lines instead of 1 line." in status
    assert reloaded == before_record
    assert reloaded["paragraph"] == record["paragraph"] == reloaded["allocation"]["dry_run_paragraph"]
    assert {key: value for key, value in later.items() if "notice" in key} == before_notice
    assert not any(a.get("sent_this_look") for a in record["actions"])


def test_fix21_unqueued_records_stay_outside_actions_and_problem(fixture, tmp_path):
    f = free_preferred(fixture)
    examples = json.loads((FIXTURE.parent.parent / "cockpit" / "row49-observations.json").read_text())[
        "not_on_queue"]
    for example in examples:
        f["running"].setdefault("sessions", []).append(
            {"sid": example["key"], "program": example["key"], "role": "quick worker"})
    counts = {p["key"]: {"lines": p["lines"]} for p in examples}
    record, saved, text = run_fixture(f, tmp_path, state=seeded(f, running=True), counts=counts)
    keys = {p["key"] for p in examples}
    rows = [p for p in record["allocation"]["programs"] if p["key"] in keys]
    assert [(p["key"], p["lines"]) for p in rows] == [(p["key"], p["lines"]) for p in examples]
    assert not keys.intersection(p["key"] for p in record["problem"]["programs"])
    assert not keys.intersection(saved["programs"])
    assert not keys.intersection(a["key"] for a in record["actions"])
    assert "3 not on the queue" in text.splitlines()[0]
    assert "would be not on queue" not in text


def duplicate_program(f, key="[ap:SECOND]", place=2):
    p = copy.deepcopy(f["programs"]["programs"][0])
    p.update(key=key, program=key, words="second queue entry", queue_place=place)
    p["start"][1] = key
    f["programs"]["programs"].append(p)
    f["prices"]["programs"][key] = copy.deepcopy(f["prices"]["programs"]["[ap:EXAMPL]"])
    return p


@pytest.fixture
def real_pace_fixture(fixture):
    """Build the fixture through the actual attach_pace producer."""
    from usage_db_quota import _pace_from_segment
    free_preferred(fixture)
    for w in fixture["windows"]:
        w["pace"] = _pace_from_segment(
            [(fixture["now"] - 86400, 50, w["resets_at"]),
             (fixture["now"], 50, w["resets_at"])],
            now=fixture["now"], resets_at=w["resets_at"], percent_now=50,
            limit_value=w["limit"], aim=95)
    return fixture


def test_real_pace_starts_on_second_look_and_records_range(real_pace_fixture):
    f = real_pace_fixture
    duplicate_program(f)
    state = seeded(f)
    state["pools"] = {}
    pr, _ = problem(f, state)
    assert not pr["programs"][0]["rule"]["start_pools"]
    assert not any(r["state"] == "starting" for r in loop.greedy_fill(pr)["programs"])
    pr, _ = problem(f, state)
    assert pr["programs"][0]["rule"]["start_pools"] == ["chatgpt:personal", "zai:main"]
    allocation = loop.greedy_fill(pr)
    assert sum(r["state"] == "starting" for r in allocation["programs"]) == 1
    assert all(p["lands"] == [50, 50] for p in allocation["pools"])


def test_real_pace_extras_when_nothing_queued(real_pace_fixture):
    f = real_pace_fixture
    pr, _ = problem(f, seeded(f, running=True))
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["lines"] == 2
    assert row["why"].startswith("Extras:")


@pytest.mark.parametrize("unit,limit", [("credits", 140000), ("usd", 20)])
@pytest.mark.parametrize("high,expected", [(89.999, 2), (90, 0), (105, 0), (None, 0)])
def test_real_pace_unfilled_is_middle_percent_not_native_units(real_pace_fixture, unit, limit,
                                                           high, expected):
    f = real_pace_fixture
    w = f["windows"][1]
    w.update(unit=unit, limit=limit)
    w["pace"]["projected_percent_at_reset"] = (
        {"h1": 10, "h6": high, "h24": 50} if high is not None else
        {"h1": None, "h6": None, "h24": None})
    pr, state = problem(f)
    assert state["pools"][w["account"]]["unfilled_looks"] == expected
    pool = next(p for p in loop.greedy_fill(pr)["pools"] if p["account"] == w["account"])
    assert pool["lands"] == ([10, high] if high is not None else [None, None])


@pytest.mark.parametrize("projections,open_room", [
    ({"h1": 140, "h6": 60, "h24": 50}, True),
    ({"h1": 50, "h6": 91, "h24": 60}, False),
    ({"h1": 50, "h6": 60, "h24": 140}, True)])
def test_ruling1_six_hour_line_owns_start_and_extras(fixture, projections, open_room):
    free_preferred(fixture)
    fixture["windows"] = fixture["windows"][:1]
    fixture["windows"][0]["pace"]["projected_percent_at_reset"] = projections
    fixture["programs"]["programs"][0]["hard"] = True
    state = seeded(fixture)
    state["pools"] = {}
    first, _ = problem(fixture, state)
    assert not first["programs"][0]["rule"]["start_pools"]
    second, _ = problem(fixture, state)
    assert bool(second["programs"][0]["rule"]["start_pools"]) is open_room
    assert (loop.greedy_fill(second)["programs"][0]["state"] == "starting") is open_room
    running, _ = problem(fixture, seeded(fixture, running=True))
    assert bool(loop.extras_pools(running, loop.FillRoom(running), [])) is open_room
    assert loop.greedy_fill(second)["pools"][0]["lands"] == [min(projections.values()), max(projections.values())]


def test_cash_day_landing_reuses_daily_burn_reader(fixture):
    w = {"id": "openrouter:main/cash_day", "account": "openrouter:main",
         "pool": "openrouter", "source_id": "cash_day", "kind": "cash", "period": "daily",
         "unit": "usd", "size": 20, "used": 2, "reset": fixture["now"] + 43200,
         "width": 86400, "basis": "measured",
         "pace": {"burn_per_day": {"d1": {"rate": 4}, "d7": {"rate": 8}}}}
    fixture["windows"].append(w)
    pr, _ = problem(fixture)
    pool = next(p for p in loop.greedy_fill(pr)["pools"] if p["account"] == w["account"])
    assert pool["lands"] == [20, 30]
    assert pool["state"] == "free"


@pytest.mark.parametrize("used,projections,expected", [
    (10, {"h1": 140, "h6": 110, "h24": 100}, "tight"),
    (10, {"h1": 110, "h6": 60, "h24": 50}, "on line"),
    (91, {"h1": 50, "h6": 50, "h24": 50}, "free"),
    (10, {"h1": 50, "h6": 50, "h24": 50}, "free")])
def test_display18_pool_words_match_pools_without_changing_gates(fixture, used, projections, expected):
    free_preferred(fixture)
    w = fixture["windows"][0]
    w.update(used=used, pace={"projected_percent_at_reset": projections})
    state = seeded(fixture, running=True)
    state["pools"][w["account"]]["ahead_hours_last"] = 1000
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, running_accounts=[w["account"]], credit_hours={w["id"]: -5},
        credit_rates={w["id"]: 1}, credit_at_last_change={w["id"]: 0})
    pr, _ = problem(fixture, state)
    rule = pr["programs"][0]["rule"]
    assert f"; {expected})" in rule["why"]
    allocation = loop.greedy_fill(pr)
    assert next(p for p in allocation["pools"] if p["binding"] == w["id"])["state"] == expected
    # Display uses the 95% aim; the existing rule still uses the 6 h 90% gate.
    assert loop.unfilled(pr["windows"][0], pr["now"], .9) is (projections["h6"] < 90)


def test_display18_records_only_the_windows_behind_a_line_cut(fixture):
    free_preferred(fixture)
    w = fixture["windows"][0]
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, running_accounts=[w["account"]], credit_hours={w["id"]: -5},
        credit_rates={w["id"]: 1}, credit_at_last_change={w["id"]: 0})
    pr, _ = problem(fixture, state)
    row = loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))
    assert row["lines"] == 1
    assert row.get("binding_windows") == [w["id"]]


def test_display18_records_the_window_that_sets_patience(fixture):
    pr, _ = problem(fixture)
    row = loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))
    assert row["wait"]["reason"] == "patience"
    assert row["wait"].get("window") == fixture["windows"][0]["id"]
    assert row.get("binding_windows") == [fixture["windows"][0]["id"]]


def test_display18_next_change_ignores_unused_resets_and_names_the_wait(fixture):
    free_preferred(fixture)
    unused = copy.deepcopy(fixture["windows"][1])
    unused.update(id="kimi:main/five_hour", account="kimi:main", pool="kimi",
                  kind="five_hour", used=0, resets_at=fixture["now"] + 60, seconds=18000)
    fixture["windows"].append(unused)
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    until = fixture["now"] + 7200
    p["rule"].update(pause="turn", until=until, account="zai:main",
                     binding_windows=["zai:main/weekly"], why="zai:main is ahead of its line")
    event = loop.greedy_fill(pr)["next_change"]
    assert event["at"] == until
    assert p["words"] in event["what"] and "wait ends" in event["what"]
    assert "kimi" not in event["what"] + event["why"]


def test_display18_next_change_names_a_binding_reset_not_every_pool(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    fixture["windows"][1]["resets_at"] = fixture["now"] + 60
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, running_accounts=["chatgpt:personal"], credit_hours={wid: -5},
        credit_rates={wid: 1}, credit_at_last_change={wid: 0})
    pr, _ = problem(fixture, state)
    event = loop.greedy_fill(pr)["next_change"]
    assert event["at"] == fixture["windows"][0]["resets_at"]
    assert "chatgpt:personal" in event["what"] and "line limit" in event["what"]
    assert pr["programs"][0]["words"] in event["what"]


def test_display18_no_next_change_when_only_unused_room_resets(fixture):
    fixture["programs"]["programs"][0]["hold"] = True
    pr, _ = problem(fixture)
    assert loop.greedy_fill(pr)["next_change"] is None


def test_display18_withdrawn_seat_names_the_seat_and_not_patience(fixture):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    old = p["ladders"]["implementers"]["seats"].pop(0)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][1]["id"]
    state["programs"]["[ap:EXAMPL]"].update(
        seats={"implementers": [{**old, "lines": 1}]},
        credit_hours={wid: -1}, running_accounts=["chatgpt:personal"])
    pr, _ = problem(fixture, state)
    row = loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))
    assert row["state"] == "waiting" and row["lines"] == 0 and not row["seats"]
    assert row["wait"]["reason"] == "seat_not_admitted"
    assert "sol61-xhigh is not admitted on the implementers ladder at flexible" in row["why"]
    assert row["wait"]["for"] == "zai:main's weekly room to reset"
    assert "/weekly" not in row["why"] and "has room" not in row["why"]


def test_display18_patience_and_pause_targets_are_sentence_ready(fixture):
    import oc_allocator_cockpit as cockpit
    pr, _ = problem(fixture)
    row = loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))
    assert row["wait"]["reason"] == "patience"
    assert "room to reset" in row["wait"]["for"]
    assert "for chatgpt:personal's weekly room to reset" in cockpit._wait_text(row["wait"])
    pr["programs"][0]["rule"].update(pause="halt", until=None, why="Dan halted this program")
    row = loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))
    assert row["wait"]["for"] == "Dan to resume it"


@pytest.mark.parametrize("patience,hours", [(12, "3.9"), (36, "11.6"), (72, "23.2")])
@pytest.mark.parametrize("fits", [True, False])
def test_display18_patience_has_one_rounded_phrasing(fixture, patience, hours, fits):
    if fits:
        free_preferred(fixture)
    fixture["programs"]["programs"][0].update(patience_hours=patience, hard=True)
    pr, _ = problem(fixture)
    row = loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))
    assert row["break_even"] == (f"waits up to about {hours} h for a preferred seat "
                                  "before taking an acceptable one")


def test_display18_loop_times_are_local_without_changing_notice_identity(tmp_path, monkeypatch):
    import time
    from oc_allocator_cockpit import _when
    stamp = 1794883540
    try:
        with monkeypatch.context() as local:
            local.setenv("TZ", "America/New_York")
            time.tzset()
            assert loop.login_reset(stamp) == _when(stamp)
            action = {"pool": "claude", "selected": "third", "target": "personal",
                      "decision_kind": "recommendation", "mode": "dry_run", "at": stamp,
                      "why": "personal resets at " + loop.login_reset(stamp)}
            line = loop.login_line(action)
            assert "Tue 17 Nov" not in line  # Monday evening locally.
            assert "Mon 16 Nov 21:45 EST" in line and "UTC" not in line
            allocation = {"notes": ["Would switch new Claude work; reset 2026-11-17 02:45:40 UTC"]}
            text = loop.plain_paragraph(allocation, [], new_state())
            assert "Mon 16 Nov 21:45 EST" in text and "UTC" not in text
            monkeypatch.setattr(loop, "record_action", lambda *a, **k: None)
            record = {}
            notice = {"kind": "other", "key": "one", "text": "Advice; look " + _when(stamp) + "."}
            loop.manager_notice(record, tmp_path / "look.json", notice)
            signature = record["manager_recommendations"]["one"]["signature"]
            notice["text"] = "Advice; look " + _when(stamp + 900) + "."
            loop.manager_notice(record, tmp_path / "look.json", notice)
            assert record["manager_recommendations"]["one"]["signature"] == signature
            assert record["manager_recommendations"]["one"]["text"] == "Advice."
    finally:
        time.tzset()


def test_display18_manager_clear_times_are_local_without_rewriting_the_saved_item(tmp_path, monkeypatch):
    import time
    old = {"text": "The login resets at 2026-11-17 02:45:40 UTC.", "signature": {"kind": "old"}}
    record = {"look": 1794883540, "allocation": {"mode": "dry_run", "needs_you": []}, "actions": []}
    state = new_state()
    state["last_manager_notice"] = {"schema": "allocator-manager-notice/1", "recommendations": {"old": old}}
    def record_action(record, path, action, **kwargs):
        action["receipt"] = {"delivery_state": "delivered"}
        record["actions"].append(copy.deepcopy(action))
    monkeypatch.setattr(loop, "record_action", record_action)
    try:
        with monkeypatch.context() as local:
            local.setenv("TZ", "America/New_York")
            time.tzset()
            flush_settled_notices(record, tmp_path / "look.json", state)
            action = record["actions"][0]
            assert "Mon 16 Nov 21:45 EST" in action["text"] and "UTC" not in action["text"]
            assert action["changes"] == {"new": [], "changed": [], "cleared": ["old"]}
            assert action["at"] == 1794883540
            assert old["text"] == "The login resets at 2026-11-17 02:45:40 UTC."
    finally:
        time.tzset()


def test_fix20_standing_work_completes_sparse_current_seats_from_cast(fixture):
    free_preferred(fixture)
    source = fixture["programs"]["programs"][0]
    seat = source["ladders"]["implementers"]["seats"][0]
    source["cast"] = [{**copy.deepcopy(seat), "role": "implementer"}]
    state = seeded(fixture, running=True)
    state["programs"][source["key"]].update(lines=3, seats={}, logins={"chatgpt": "personal"})
    pr, _ = problem(fixture, state)
    before = copy.deepcopy(pr)
    room = loop.FillRoom(pr)
    hours = (pr["periods"][0]["end"] - pr["now"]) / 3600
    wid = fixture["windows"][0]["id"]
    assert room.used.get(wid, 0) == pytest.approx(.1 * hours * 3)
    assert room.counts["chatgpt"] == 3
    assert pr == before
    pr["programs"][0]["cast"] = []
    unknown = loop.FillRoom(pr)
    assert "implementers" in unknown.standing_unknowns[source["key"]]


@pytest.mark.parametrize("pool,label", [("claude", "third"), ("chatgpt", "personal")])
def test_login_room_uses_p90_room_to_ninety_five_not_a_burn_forecast(pool, label):
    now = 1794883540
    wid = f"{pool}:{label}/weekly"
    window = {"id": wid, "account": f"{pool}:{label}", "pool": pool, "kind": "weekly",
              "scope": "account", "limit": 100, "used": 92, "unit": "points",
              "basis": "measured", "seconds": 604800, "resets_at": now + 86400,
              "paced_room": [.1], "pace": {"projected_percent_at_reset": {"h1": 380, "h6": 250}}}
    pr = {"now": now, "language": {"defaults": {"aim": .95, "hard_cap": 1, "window_watch": .9}},
          "windows": [window], "programs": [], "periods": [{"end": now + 3600}], "seat_caps": {}}
    room = loop.FillRoom(pr)
    room.used[wid] = 2
    assert loop.pool_login_room(pr, room, window["account"])["available"]
    assert not loop.pool_login_room(pr, room, window["account"], new_work={wid: 1.1})["available"]
    window["used"] = 100
    assert not loop.pool_login_room(pr, room, window["account"])["available"]


def test_fix20_full_looks_hold_a_login_notice_then_send_once(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    fixture["running"]["chatgpt_active"] = "work"
    state = seeded(fixture, running=True)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None:
                        calls.append((args, text)) or manager_result())
    first, state, _ = run_fixture(fixture, tmp_path, state=state, notices_settled=False)
    assert calls == [] and first.get("manager_notice_pending")
    fixture["now"] += 900
    second, state, _ = run_fixture(fixture, tmp_path, state=state, notices_settled=False)
    assert len(calls) == 1 and "--manager" in calls[0][0]
    assert any(a["kind"] == "manager_notice" for a in second["actions"])
    fixture["now"] += 900
    run_fixture(fixture, tmp_path, state=state, notices_settled=False)
    assert len(calls) == 1


def test_selected_entry_without_start_yields_pool_to_next(real_pace_fixture, tmp_path, monkeypatch):
    f = real_pace_fixture
    duplicate_program(f)
    f["programs"]["programs"][0]["start"] = None
    # Isolate A2 from the broken landing gate in the counterfactual runtime.
    pr, _ = problem(f)
    for p in pr["programs"]:
        p["rule"]["start_pools"] = ["chatgpt:personal", "zai:main"]
    preview = loop.greedy_fill(pr)
    assert preview["programs"][0]["state"] == "waiting"
    assert preview["programs"][1]["state"] == "starting"
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda arguments, *args, **kw:
                        calls.append(arguments) or {"exit_code": 0, "stdout": "", "stderr": ""})
    record, _, _ = run_fixture(f, tmp_path)
    rows = record["allocation"]["programs"]
    assert rows[0]["state"] == "waiting"
    assert rows[1]["state"] == "starting"
    needs = [line for line in record["allocation"]["needs_you"] if "missing start" in line]
    assert len(needs) == 1
    assert f["programs"]["programs"][0]["words"] in needs[0]
    assert all(word in needs[0] for word in ("launch mode", "authority", "model"))
    assert len(calls) == 1 and calls[0][1] == "[ap:SECOND]" and "--dry-run" in calls[0]
    assert not any(a["attempted"] and not a.get("dry_run") for a in record["actions"])


def test_queued_credit_does_not_bank_before_start(real_pace_fixture, tmp_path, monkeypatch):
    f = real_pace_fixture
    f["programs"]["programs"][0]["hard"] = True
    state = seeded(f)
    state["pools"] = {}
    # Include credit banked by the old loop, not just a brand-new queue entry.
    state["programs"]["[ap:EXAMPL]"].update(
        credit_hours={w["id"]: 24 for w in f["windows"]},
        credit_units={w["id"]: 10 for w in f["windows"]})
    state["last_look_at"] = f["now"] - 86400
    pr, _ = problem(f, state)
    loop.update_credits(pr, state, {}, since=state["last_look_at"])
    assert set(state["programs"]["[ap:EXAMPL]"]["credit_units"].values()) == {0}
    state["pools"] = {}
    monkeypatch.setattr(loop, "_launch", lambda *args, **kw:
                        {"exit_code": 0, "stdout": "", "stderr": ""})
    record, state, _ = run_fixture(f, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["state"] == "waiting"
    f["now"] += 900
    record, state, _ = run_fixture(f, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["state"] == "starting"
    saved = state["programs"]["[ap:EXAMPL]"]
    assert set(saved["credit_units"].values()) == {0}
    assert set(saved["credit_hours"].values()) == {0}
    # Observe the first running look without attributing any time in the queue: a live session,
    # because the saved state alone never reads as running.
    saved.update(state="running", lines=1)
    observing(f, "[ap:EXAMPL]")
    f["now"] += 900
    record, _, _ = run_fixture(f, tmp_path, state=state)
    assert record["problem"]["programs"][0]["rule"]["lines"] == 1
    assert record["allocation"]["programs"][0]["lines"] == 1


@pytest.fixture
def native_ledger(tmp_path, monkeypatch):
    """Use a fixture ledger and a writer connection owned by its calling thread."""
    import sqlite3
    from contextlib import closing
    from usage_db_store import connect, upsert_call, upsert_session
    path = tmp_path / "usage.sqlite"
    db = connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    upsert_session(db, {"id": "cursor-session", "seat_role": "implementer",
                        "program_root": "[ap:EXAMPL]", "model": "glm-5.3",
                        "thinking_level": "max", "attribution": "fixture"})
    db.commit()
    monkeypatch.setenv("OC_USAGE_DB", str(path))

    def insert(ident, at, cost=10):
        with closing(sqlite3.connect(path)) as writer:
            upsert_call(writer, {"id": ident, "session_id": "cursor-session", "timestamp": at,
                        "model": "glm-5.3", "thinking_level": "max",
                        "provider": "zai-coding-plan", "billing_account": "main",
                        "glm_credits": cost, "api_proxy_usd": 0.1, "duration_ms": 3600000,
                         "output": 100, "reasoning": 20, "usage_known": 1})
            writer.commit()

    yield db, insert
    db.close()


def native_inputs(f, tmp_path):
    paths = {}
    for name in ("windows", "programs", "running"):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(f[name]))
        paths[name] = str(path)
    return paths


def native_look(f, state, directory, paths):
    seed_queue_rows(f)
    args = types.SimpleNamespace(now=f["now"], prices=None, usage=None, statements=None, **paths)
    windows, programs, prices, running, counts, now = loop.read_live(args, state)
    return loop.perform_look(windows, programs, prices, running, state, directory, now, counts=counts)


def test_five_program_intake_collects_shared_pricing_notes_once_at_source(fixture, tmp_path, monkeypatch):
    """Exercise the collection loop, not just the text renderer's old-look repair."""
    f = fixture
    notes_fixture = json.loads((FIXTURE.parent.parent / "cockpit" / "notes-0230.json").read_text())
    for index in range(2, 6):
        duplicate_program(f, key=f"[ap:PROGRAM{index}]", place=index)
    for p in f["programs"]["programs"]:
        p["hold"] = True  # This fixture checks notes, never sends or starts work.
    paths = native_inputs(f, tmp_path)
    telemetry = copy.deepcopy(f["prices"])
    shared = notes_fixture["shared_notes"]
    telemetry["notes"] = [shared[0], "Telemetry keeps its distinct unmeasured label."]
    monkeypatch.setattr(loop, "read_telemetry", lambda *args: copy.deepcopy(telemetry))
    evaluator = importlib.import_module("oc_allocator_price")
    calls = []
    def ratios(program, context):
        calls.append(program["key"])
        return {**copy.deepcopy(telemetry["programs"][program["key"]]),
                "fallbacks": [*shared, f"{program['key']}: a distinct pricing detail; unmeasured"]}
    monkeypatch.setattr(evaluator, "option_ratios", ratios)
    args = types.SimpleNamespace(now=f["now"], prices=None, usage=None, statements=None, **paths)
    windows, programs, prices, running, counts, now = loop.read_live(args, seeded(f))
    assert len(calls) == 5
    expected = list(dict.fromkeys([*telemetry["notes"], *shared, *(
        f"{p['key']}: a distinct pricing detail; unmeasured" for p in programs["programs"])]))
    assert len(prices["notes"]) == len(set(prices["notes"]))
    assert set(prices["notes"]) == set(expected)
    for p in programs["programs"]:
        assert prices["programs"][p["key"]] == telemetry["programs"][p["key"]]
    seed_queue_rows(f)
    record, _, cockpit = loop.perform_look(windows, programs, prices, running, seeded(f),
                                          tmp_path / "result", now, counts=counts)
    recorded = record["allocation"]["notes"]
    assert all(recorded.count(note) == 1 for note in expected)
    assert "Priced from the same model in another role: claude-opus-5-5@max (" in cockpit


@pytest.mark.parametrize("commit_timing", ["after_look", "during_snapshot"])
def test_late_ledger_call_debits_credit_and_cap_once(real_pace_fixture, native_ledger,
                                                   tmp_path, monkeypatch, commit_timing):
    f = real_pace_fixture
    month = copy.deepcopy(f["windows"][1])
    month.update(id="zai:main/monthly", kind="monthly", limit=2000, seconds=30 * 86400,
                 resets_at=f["now"] + 30 * 86400)
    f["windows"].append(month)
    f["programs"]["programs"][0].update(cap={"zai": 5}, hard=True)
    f["running"]["sessions"] = [{"sid": "cursor-session", "program": "[ap:EXAMPL]",
                                  "seat_role": "implementer"}]
    paths = native_inputs(f, tmp_path)
    directory = tmp_path / "looks-state"
    state = seeded(f, running=True)
    state["last_look_at"] = f["now"] - 900
    _, state, _ = native_look(f, state, directory, paths)
    initial_time = f["now"]
    f["now"] += 900
    _, insert = native_ledger
    if commit_timing == "during_snapshot":
        import allocator_telemetry
        original = allocator_telemetry._rows
        committed = []

        def rows_then_commit(db, since, until):
            rows = original(db, since, until)
            if until == f["now"] and not committed:
                committed.append(True)
                insert("delayed-call", initial_time + 840)
            return rows

        monkeypatch.setattr(allocator_telemetry, "_rows", rows_then_commit)
    _, state, _ = native_look(f, state, directory, paths)
    if commit_timing == "after_look":
        insert("delayed-call", initial_time + 840)
    saved = state["programs"]["[ap:EXAMPL]"]
    wid = "zai:main/weekly"
    before = saved["credit_units"][wid]
    f["now"] += 900
    record, state, _ = native_look(f, state, directory, paths)
    saved = state["programs"]["[ap:EXAMPL]"]
    pace = saved["credit_rates"][wid]
    assert record["problem"]["programs"][0]["measured_spend"][wid] == 10
    assert saved["credit_units"][wid] == pytest.approx(before + pace / 4 - 10)
    assert saved["cap_spend"][wid] == 10
    assert saved["cap_spend"][month["id"]] == 10
    assert record["problem"]["programs"][0]["measured_spend"][month["id"]] == 10
    assert record["problem"]["programs"][0]["rule"]["pause"] == "cap"
    assert "delayed-call" in state["spend_cursor"]["seen"]
    before = saved["credit_units"][wid]
    f["now"] += 900
    record, state, _ = native_look(f, state, directory, paths)
    saved = state["programs"]["[ap:EXAMPL]"]
    assert record["problem"]["programs"][0]["measured_spend"] == {}
    assert saved["cap_spend"][wid] == 10
    assert saved["credit_units"][wid] == pytest.approx(before + saved["credit_rates"][wid] / 4)
    f["now"] += 3 * 3600
    _, state, _ = native_look(f, state, directory, paths)
    assert "delayed-call" not in state["spend_cursor"]["seen"]
    assert state["programs"]["[ap:EXAMPL]"]["cap_spend"][wid] == 10


def test_fresh_native_look_bootstraps_and_charges_an_unseen_old_call_once(
        real_pace_fixture, native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0]["hold"] = True
    paths = native_inputs(f, tmp_path)
    _, insert = native_ledger
    insert("before-state", f["now"] - 60)
    argv = [arg for name, path in paths.items() for arg in ("--" + name, path)]
    assert loop.main_run([*argv, "--now", str(f["now"])]) == 0
    state = loop._load_loop_state()
    assert loop.latest_record(tmp_path, state)
    assert state["last_look_at"] == f["now"]
    assert "before-state" in state["spend_cursor"]["seen"]
    # A priced call first seen after bootstrap is charged once and then remembered by its id.
    insert("late-before-state", f["now"] - 30)
    assert loop.main_run([*argv, "--now", str(f["now"] + 900)]) == 0
    state = loop._load_loop_state()
    assert "late-before-state" in state["spend_cursor"]["seen"]
    assert loop.main_run([*argv, "--now", str(f["now"] + 1800)]) == 0
    assert "late-before-state" in loop._load_loop_state()["spend_cursor"]["seen"]


def test_overlap_recovers_unpriced_call_when_it_becomes_priced(real_pace_fixture,
                                                              native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0].update(hold=True, hard=True)
    paths = native_inputs(f, tmp_path)
    state = seeded(f, running=True)
    state["last_look_at"] = f["now"] - 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    _, insert = native_ledger
    at = f["now"] + 60
    insert("price-later", at, cost=None)
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert "price-later" not in state.get("spend_cursor", {}).get("seen", {})
    insert("price-later", at, cost=10)
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPL]"]["cap_spend"]["zai:main/weekly"] == 10


def test_existing_state_baselines_overlap_only_on_migration(real_pace_fixture,
                                                           native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0].update(hold=True, hard=True)
    paths = native_inputs(f, tmp_path)
    state = seeded(f, running=True)
    state.pop("spend_cursor", None)   # a pre-engine state baselines the overlap once, as it always did
    state["last_look_at"] = f["now"] - 900
    state["programs"]["[ap:EXAMPL]"]["cap_spend"] = {"zai:main/weekly": 7}
    _, insert = native_ledger
    insert("already-counted", f["now"] - 1000, cost=7)
    insert("since-last-look", f["now"] - 60, cost=3)
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPL]"]["cap_spend"]["zai:main/weekly"] == 10
    assert set(state["spend_cursor"]["seen"]) == {"already-counted", "since-last-look"}
    # The migration baseline is not a permanent floor: a previously invisible
    # pre-boundary call can be recovered on the next ordinary overlap.
    insert("late-migration-call", f["now"] - 950, cost=2)
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPL]"]["cap_spend"]["zai:main/weekly"] == 12


def test_long_gap_keeps_full_interval_and_exact_overlap_boundary(real_pace_fixture,
                                                                native_ledger, tmp_path):
    f = real_pace_fixture
    f["programs"]["programs"][0].update(hold=True, hard=True)
    paths = native_inputs(f, tmp_path)
    state = seeded(f, running=True)
    state["last_look_at"] = f["now"] - 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    _, insert = native_ledger
    insert("at-overlap-edge", f["now"] - 2 * 3600, cost=2)
    insert("inside-long-gap", f["now"] + 60, cost=3)
    f["now"] += 5 * 3600
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPL]"]["cap_spend"]["zai:main/weekly"] == 5
    assert state["spend_cursor"]["seen"] == {}
    f["now"] += 900
    _, state, _ = native_look(f, state, tmp_path / "looks-state", paths)
    assert state["programs"]["[ap:EXAMPL]"]["cap_spend"]["zai:main/weekly"] == 5


@pytest.mark.parametrize("class_name,reset,expected", [
    ("ordinary", 18, "waiting"), ("ordinary", 96, "starting"),
    ("critical", 18, "starting"), ("critical", 96, "starting"),
])
def test_dans_twelve_line_hour_example(fixture, class_name, reset, expected):
    fixture["windows"][0]["resets_at"] = fixture["now"] + reset * 3600
    p = fixture["programs"]["programs"][0]
    p.update({"class": class_name, **fixture["programs"]["language"]["classes"][class_name]})
    pr, _ = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == expected
    if expected == "waiting":
        assert row["wait"]["reason"] == "patience"
        assert row["wait"]["until"] == fixture["windows"][0]["resets_at"]
    else:
        assert row["seats"]["implementers"][0]["agent"] == "glm53sub-max"


def test_expiring_room_beats_ladder_order_and_speed(fixture):
    free_preferred(fixture)
    seats = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"]
    seats[1].update(q=1, tier="preferred")
    fixture["windows"][0]["resets_at"] = fixture["now"] + 6 * 86400
    fixture["windows"][1]["resets_at"] = fixture["now"] + 24 * 3600
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["speed"][seats[0]["seat"]] = 3
    p, _ = problem(fixture)
    assert loop.greedy_fill(p)["programs"][0]["seats"]["implementers"][0]["agent"] == "glm53sub-max"
    seats[1].update(q=0.8, tier="acceptable")
    p, _ = problem(fixture)
    assert loop.greedy_fill(p)["programs"][0]["seats"]["implementers"][0]["agent"] == "sol61-xhigh"


def test_claude_login_summary_is_first_expiring_work_not_last_role(fixture):
    readings = typed_prices(json.loads(FIXTURE.with_name("claude-login-readings.json").read_text()))
    fixture["now"] = readings["now"]
    fixture["windows"] = [
        {**fixture["windows"][0], "id": f"claude:{r['label']}/weekly",
         "account": f"claude:{r['label']}", "pool": "claude", "used": r["used"],
         "resets_at": r["resets_at"], "reserve_per_day": r["reserve_per_day"],
             "pace": {"projected_percent_at_reset": {"h1": 50, "h6": 50}}}
        for r in readings["readings"]]
    p = fixture["programs"]["programs"][0]
    p.update({"class": "critical", "share": 1, "patience_hours": 12, "max_lines": 1})
    seat = {"agent": "opus55-xhigh", "seat": "claude-opus-5-5@xhigh",
            "tier": "preferred", "rating": 1, "q": 1,
            "routes": [{"agent": "opus55-xhigh", "pool": "claude"}]}
    p["ladders"] = {
        "implementers": {"roles": ["implementer"], "seats": [seat]},
        "conductor": {"roles": ["Conductor"], "seats": [copy.deepcopy(seat)]}}
    cells = lambda rate: {w["id"]: {"mean": rate, "p90": rate, "label": "measured"}
                          for w in fixture["windows"]}
    fixture["prices"]["programs"][p["key"]].update(
        backlog_line_hours=None,
        prices={(seat['seat'], "implementers"): cells(.5),
                (seat['seat'], "conductor"): cells(.25)})
    pr, _ = problem(fixture)
    room = loop.FillRoom(pr)
    row = loop.fill_program(pr, pr["programs"][0], room)
    # Work on third fills its period-zero room first, then the conductor spills
    # to personal. The global selector must name the first room, not the last.
    assert room.used["claude:third/weekly"] == pytest.approx(3)
    assert room.used["claude:personal/weekly"] == pytest.approx(1.5)
    assert row["logins"]["claude"] == readings["expected"]
    assert loop.greedy_fill(pr)["programs"][0]["logins"]["claude"] == readings["expected"]


def test_claude_live_sidecar_overflow_keeps_first_login(fixture):
    live = typed_prices(json.loads(FIXTURE.with_name("claude-live-choice.json").read_text()))
    pr, _ = problem(fixture)
    pr.update(now=live["now"], windows=live["windows"],
              periods=[{"start": live["now"], "end": live["period_end"]}])
    p = pr["programs"][0]
    p.update(share=1, state="running", care="careful", backlog_line_hours=None,
             rule={"lines": live["lines"], "watch": [], "hard": [], "start_pools": []},
             credit_hours=live["credit_hours"], max_lines=live["lines"])
    p["current"]["lines"] = live["lines"]
    p["ladders"], p["prices"], p["overhead_seat_hours_per_hour"] = {}, {}, {}
    eta = {}
    for role in live["roles"]:
        name, seat = role["ladder"], role["seat"]
        p["ladders"][name] = {"roles": [role["role"]], "seats": [{
            "agent": role["agent"], "seat": seat, "q": 1, "tier": "preferred",
            "routes": [{"agent": role["agent"], "pool": "claude"}]}]}
        p["prices"][f"{seat}|{name}"] = {
            f"claude:{label}/weekly": {"mean": mu, "p90": high, "label": "prior"}
            for label, (mu, high) in role["costs"].items()}
        eta[name] = role["eta"]
        p["overhead_seat_hours_per_hour"][name] = role["overhead"]
    p["options"] = [{"audit_level": "standard", "q": 1, "eta": eta}]
    p["rules"] = {"deciding_ladders": ["deciding"]}
    room, fresh = loop.FillRoom(pr), {}
    row = loop.fill_program(pr, p, room)
    assert room.used["claude:third/weekly"] == pytest.approx(1.7215338594084248)
    assert room.used["claude:personal/weekly"] == pytest.approx(.8785923159596257 * .8967)
    assert row["logins"]["claude"] == live["expected"]
    loop.fill_program(pr, p, loop.FillRoom(pr), fresh_logins=fresh)
    assert fresh[p["key"]]["claude"] == live["expected"]


def test_credits_debt_depth_and_no_pause_reset(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    wid = fixture["windows"][0]["id"]
    rate = loop.line_rate(p["windows"][0], fixture["now"], .95) / 3
    loop.update_credits(p, state, {"[ap:EXAMPL]": {wid: 20}}, since=fixture["now"] - 3600)
    assert state["programs"]["[ap:EXAMPL]"]["credit_units"][wid] == pytest.approx(rate - 20)
    debt = state["programs"]["[ap:EXAMPL]"]["credit_units"][wid]
    state["programs"]["[ap:EXAMPL]"]["state"] = "paused"
    loop.update_credits(p, state, {}, since=fixture["now"] - 3600)
    assert state["programs"]["[ap:EXAMPL]"]["credit_units"][wid] == pytest.approx(debt + rate)
    loop.update_credits(p, state, {}, since=fixture["now"] - 100 * 3600)
    assert state["programs"]["[ap:EXAMPL]"]["credit_hours"][wid] == pytest.approx(24)
    assert all("5h" not in key for key in state["programs"]["[ap:EXAMPL]"]["credit_hours"])


@pytest.mark.parametrize("delta,lines", [(-3.999, 2), (-4, 1), (3.999, 2), (4, 3)])
def test_throttle_threshold_and_one_step(fixture, delta, lines):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPL]"]
    wid = fixture["windows"][0]["id"]
    saved.update(lines=2, running_accounts=["chatgpt:personal"],
                 credit_hours={wid: delta}, credit_at_last_change={wid: 0}, credit_rates={wid: 1})
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == lines


def test_throttle_hysteresis_and_dans_hold(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPL]"]
    wid = fixture["windows"][0]["id"]
    saved.update(lines=2, running_accounts=["chatgpt:personal"],
                 credit_hours={wid: -8}, credit_at_last_change={wid: -4}, credit_rates={wid: 1})
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == 1
    saved.update(lines=1, credit_at_last_change={wid: -8})
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == 1
    fixture["programs"]["programs"][0]["hold_lines"] = 2
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["lines"] == 2


@pytest.mark.parametrize("alternative_delta", [-8, 8])
def test_unused_pool_never_changes_lines(fixture, alternative_delta):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPL]"]
    used, unused = (w["id"] for w in fixture["windows"])
    saved.update(lines=2, running_accounts=["chatgpt:personal"],
                 credit_hours={used: 0, unused: alternative_delta},
                 credit_at_last_change={used: 0, unused: 0},
                 credit_rates={used: 1, unused: 1})
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["rule"]["lines"] == 2
    # An unused account cannot withhold a real gain on the chosen account either.
    saved["credit_hours"][used] = 4
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["rule"]["lines"] == 3
    saved["credit_hours"][used] = -4
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["rule"]["lines"] == 1


def test_unused_cash_day_cannot_throttle_chatgpt_share_spender(fixture):
    free_preferred(fixture)
    start = fixture["now"]
    fixture["windows"][0].update(used=0, resets_at=start + 7 * 86400)
    cash = copy.deepcopy(fixture["windows"][0])
    cash.update(id="openrouter:main/cash_day", account="openrouter:main", pool="openrouter",
                kind="cash_day", seconds=86400, resets_at=start + 8 * 3600, used=0,
                limit=20, unit="usd")
    fixture["windows"].append(cash)
    p = fixture["programs"]["programs"][0]
    p["ladders"]["implementers"]["seats"].append(
        {"agent": "cash-alternative", "seat": "glm-5.3@max", "q": .8, "tier": "acceptable",
         "routes": [{"agent": "cash-alternative", "pool": "openrouter:main"}]})
    state = seeded(fixture, running=True)
    saved = state["programs"][p["key"]]
    saved.update(lines=2, running_accounts=["chatgpt:personal"])
    pr, _ = problem(fixture, state)
    for w in pr["windows"]:
        rate = p["share"] * max(0, loop.line_rate(w, start, .95) or 0)
        if rate:
            saved.setdefault("credit_rates", {})[w["id"]] = rate
            saved.setdefault("credit_units", {})[w["id"]] = 16 * rate
            saved.setdefault("credit_hours", {})[w["id"]] = 16
    saved["credit_at_last_change"] = copy.deepcopy(saved["credit_hours"])
    fixture["now"] += 5 * 3600
    pr = loop.build_problem(fixture["windows"], fixture["programs"], fixture["prices"],
                            state, fixture["now"])
    wid = fixture["windows"][0]["id"]
    rate = p["share"] * loop.line_rate(pr["windows"][0], fixture["now"], .95)
    loop.update_credits(pr, state, {p["key"]: {wid: 5 * rate}}, since=start)
    assert saved["credit_hours"][cash["id"]] == pytest.approx(11)
    loop.apply_rules(pr, state)
    assert pr["programs"][0]["rule"]["lines"] == 2


def test_no_active_bucket_cannot_raise_from_admission_only(fixture):
    state = seeded(free_preferred(fixture), running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, running_accounts=[], credit_hours={wid: 8}, credit_rates={wid: 1})
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["rule"]["lines"] == 2


def daemon_snapshot():
    return typed_prices(json.loads(FIXTURE.with_name("daemon-zero-base.json").read_text()))


def test_recorded_daemon_zero_base_never_becomes_zero_at_seat_stand(fixture):
    snapshot = daemon_snapshot()
    pr, _ = problem(free_preferred(fixture), seeded(fixture, running=True))
    p = pr["programs"][0]
    p.update(current=snapshot["current"], state=snapshot["state"], rule=snapshot["rule"])
    row = loop.row_template(p)
    row["seats"] = {"implementers": [
        {"agent": "sol61-max", "seat": "gpt-6.1-sol@max", "lines": 1}]}
    row["why"] = "preferred seats fit"
    loop.keep_stable(row, p, pr["language"]["defaults"], snapshot["now"])
    assert row["state"] == "running" and row["lines"] > 0


@pytest.mark.parametrize("state_name,lines,expected", [
    ("running", 0, 2), ("running", 1, 1),
    ("paused", 0, 0), ("halted", 0, 0), ("held", 0, 0),
])
def test_observation_repairs_only_impossible_running_zero(fixture, state_name, lines, expected):
    snapshot = daemon_snapshot()
    compiled = fixture["programs"]["programs"][0]
    compiled.update(key=snapshot["key"], program=snapshot["key"])
    compiled["hold"] = state_name == "held"
    state = new_state()
    state["programs"][snapshot["key"]] = {
        **copy.deepcopy(snapshot["current"]), "state": state_name, "lines": lines}
    running = {"sessions": [
        {"sid": f"glm-{i}", "program": snapshot["key"], "seat_role": "implementer",
         "model": "glm-5.3", "thinking_level": "max", "pool": "zai:main"}
        for i in range(snapshot["observed_lines"])]}
    loop.observe(fixture["programs"], running, state)
    assert state["programs"][snapshot["key"]]["lines"] == expected
    if state_name in {"paused", "halted", "held"}:
        assert state["programs"][snapshot["key"]]["state"] == state_name


@pytest.mark.parametrize("has_start", [True, False])
def test_lifted_hold_rejoins_queue_and_never_steers_an_unstarted_root(fixture, tmp_path,
                                                                   monkeypatch, has_start):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["hold"] = False
    if not has_start:
        p["start"] = None
    state = seeded(fixture)
    state["programs"][p["key"]].update(state="held", lines=0)
    state["pools"] = {}
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, *a, **kw: calls.append(args) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert record["problem"]["programs"][0]["state"] == "queued"
    assert record["allocation"]["programs"][0]["state"] == "waiting"
    assert record["allocation"]["programs"][0]["lines"] == 0 and not calls
    fixture["now"] += 900
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    if has_start:
        assert row["state"] == "starting" and row["lines"] == 1
        assert len(calls) == 1 and calls[0][0] == "launch" and "--dry-run" in calls[0]
    else:
        assert row["state"] == "waiting" and row["lines"] == 0 and not calls
        assert any("missing start" in text for text in record["allocation"]["needs_you"])
    assert not any(a["kind"] == "steer" for a in record["actions"])


def test_forecast_fallback_keeps_running_positive_with_old_zero(fixture):
    state = seeded(free_preferred(fixture), running=True)
    state["programs"]["[ap:EXAMPL]"]["lines"] = 0
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    p["credit_hours"] = {w["id"]: -1 for w in pr["windows"]}
    row = loop.fill_program(pr, p, loop.FillRoom(pr))
    assert row["state"] == "running" and row["lines"] > 0


@pytest.mark.parametrize("crash_after_send", [False, True])
def test_a_steer_commits_once_and_the_next_look_never_resends_it(fixture, tmp_path, monkeypatch,
                                                                crash_after_send):
    free_preferred(fixture)
    fixture["prices"].pop("committed_p90", None)
    fixture["windows"][0]["used"] = 99
    fixture["programs"]["programs"][0]["hard"] = True
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["[ap:EXAMPL]"])
    before = {"implementers": [
        {"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]}
    state["programs"]["[ap:EXAMPL]"].update(lines=2, seats=before,
                                          logins={"chatgpt": "personal"})
    original = copy.deepcopy(state)

    def counts():
        from engine.store import Store
        with Store.open() as store:
            return (len(store.read("SELECT 1 FROM alloc_directives")),
                    len(store.read("SELECT 1 FROM msg_messages")))

    if crash_after_send:
        def crash(phase):
            if phase == "after_action":
                raise RuntimeError("fixture crash after receipt")
        with pytest.raises(RuntimeError, match="fixture crash"):
            run_fixture(fixture, tmp_path, state=state, crash=crash)
        assert counts() == (1, 1)   # the directive and its message committed together
        state = original
    else:
        record, state, _ = run_fixture(fixture, tmp_path, state=state)
        steers = [a for a in record["actions"] if a["kind"] == "steer"]
        assert len(steers) == 1 and steers[0]["receipt"]["delivery_state"] == "pending"
        assert counts() == (1, 1)
    fixture["now"] += 900
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert not [a for a in record["actions"] if a["kind"] == "steer"]
    assert counts() == (1, 1)   # the next look recovers the recorded steer; it is never sent again
    assert record["allocation"]["due_next"]


def near_wall_running_problem(fixture):
    """Audit F1: used 87, current commitments 2 + 10, proposed 4 + 10."""
    free_preferred(fixture)
    duplicate_program(fixture)
    fixture["windows"] = fixture["windows"][:1]
    w = fixture["windows"][0]
    w.update(used=87, resets_at=fixture["now"] + 6 * 3600, pace={})
    fixture["prices"].pop("committed_p90", None)
    state = seeded(fixture, running=True)
    state["programs"]["[ap:SECOND]"] = copy.deepcopy(state["programs"]["[ap:EXAMPL]"])
    for index, p in enumerate(fixture["programs"]["programs"]):
        p["ladders"]["implementers"]["seats"] = p["ladders"]["implementers"]["seats"][:1]
        cell = fixture["prices"]["programs"][p["key"]]["prices"][("gpt-6.1-sol@xhigh", "implementers")][w["id"]]
        cell.update(mean=(2 if index == 0 else 10) / 6, p90=(2 if index == 0 else 10) / 6)
        saved = state["programs"][p["key"]]
        saved.update(seats={"implementers": [
            {"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]},
            logins={"chatgpt": "personal"}, running_accounts=["chatgpt:personal"],
            credit_hours={w["id"]: 4 if index == 0 else 0}, credit_rates={w["id"]: 1})
    pr, _ = problem(fixture, state)
    assert pr["windows"][0]["committed_p90"] == pytest.approx(12)
    assert pr["programs"][0]["rule"]["lines"] == 2
    return pr


def test_fill_room_keeps_surviving_commitments_at_wall(fixture):
    pr = near_wall_running_problem(fixture)
    rows = loop.greedy_fill(pr)["programs"]
    wid = pr["windows"][0]["id"]
    costs = [loop.cost_profile(p, row, pr["windows"], 6).get(wid, [])
             for p, row in zip(pr["programs"], rows)]
    total = loop.combined_p90([(sum(mu for mu, _ in parts), loop.combined_p90(parts, .5))
                              for parts in costs], .25)
    assert 87 + total <= 100
    assert rows[0]["lines"] == 1 and rows[1]["lines"] == 1
    assert all(row["state"] == "running" for row in rows)  # No new pauser.


def test_fill_room_seeds_every_running_cost_and_replaces_refit(fixture):
    pr = near_wall_running_problem(fixture)
    room = loop.FillRoom(pr)
    wid = pr["windows"][0]["id"]
    assert room.used[wid] == pytest.approx(12)
    assert room.counts["chatgpt"] == 2
    # Replacing a running entry must release that entry, not its neighbor,
    # and must not count either program twice when a forecast refit fails.
    row = loop.fill_program(pr, pr["programs"][0], room)
    assert row["lines"] == 1
    assert room.used[wid] == pytest.approx(12)
    assert room.counts["chatgpt"] == 2
    # A later refit and reservation is a replacement, not an appended copy.
    loop.reserve_current(room, pr["programs"][1], pr["programs"][1]["current"])
    assert room.used[wid] == pytest.approx(12)
    assert room.counts["chatgpt"] == 2


@pytest.mark.parametrize("chosen_pool,expected", [("zai", 2), ("chatgpt", 1)])
def test_watch_clamps_only_chosen_or_candidate_account(fixture, chosen_pool, expected):
    free_preferred(fixture)
    watched = copy.deepcopy(fixture["windows"][0])
    watched.update(id="chatgpt:personal/5h", kind="rolling_5h", resets_at=None,
                   seconds=18000, used=90)
    fixture["windows"].append(watched)
    compiled = fixture["programs"]["programs"][0]
    compiled.update(hold_lines=2, hard=True)
    chosen = compiled["ladders"]["implementers"]["seats"][1 if chosen_pool == "zai" else 0]
    state = seeded(fixture, running=True)
    state["programs"][compiled["key"]].update(
        seats={"implementers": [{**chosen, "lines": 1}]},
        logins={chosen_pool: "main" if chosen_pool == "zai" else "personal"},
        running_accounts=["zai:main" if chosen_pool == "zai" else "chatgpt:personal"])
    # Force the current-seat fallback, including unmeasured rolling-window price.
    # The watch must still hold an increase there, but not on an unused route.
    if chosen_pool == "chatgpt":
        compiled["ladders"]["implementers"]["seats"] = [chosen]
    pr, _ = problem(fixture, state)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == "running" and row["lines"] == expected
    assert row["seats"]["implementers"][0]["seat"] == chosen["seat"]


def test_unused_watch_does_not_bypass_seat_stand(fixture):
    free_preferred(fixture)
    watched = copy.deepcopy(fixture["windows"][0])
    watched.update(id="chatgpt:personal/5h", kind="rolling_5h", resets_at=None,
                   seconds=18000, used=90)
    fixture["windows"].append(watched)
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    p["current"].update(seats={"implementers": [
        {"agent": "glm53sub-max", "seat": "glm-5.3@max", "lines": 1}]},
        logins={"zai": "main"}, since=fixture["now"] - 60)
    row = loop.row_template(p)
    row["seats"] = {"implementers": [
        {"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]}
    loop.keep_stable(row, p, pr["language"]["defaults"], fixture["now"])
    assert row["seats"] == p["current"]["seats"]


def test_reset_splits_priced_spend_and_keeps_cap_debit_once(fixture, tmp_path):
    free_preferred(fixture)
    now = fixture["now"]
    w = fixture["windows"][0]
    w.update(used=0, resets_at=now + 162 * 3600)
    month = copy.deepcopy(w)
    month.update(id="chatgpt:personal/monthly", kind="monthly", seconds=30 * 86400,
                 resets_at=now + 20 * 86400)
    fixture["windows"].append(month)
    fixture["prices"].pop("spend")
    fixture["prices"]["priced_cells"] = [
        {"id": name, "timestamp": now - ago * 3600, "program": "[ap:EXAMPL]",
         "pool": "chatgpt:personal", "unit": "points", "cost": cost}
        for name, ago, cost in (("old-week", 6 + 1 / 3600, 10), ("new-week", 1, 2), ("at-reset", 6, 3))]
    state = seeded(fixture, running=True)
    state.update(last_look_at=now - 12 * 3600, spend_cursor={"started_at": None, "seen": {}})
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, running_accounts=["chatgpt:personal"],
        credit_units={w["id"]: 100}, credit_hours={w["id"]: 10},
        credit_rates={w["id"]: 1}, credit_resets={w["id"]: now - 6 * 3600},
        credit_at_last_change={w["id"]: 10})
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["problem"]["programs"][0]
    assert row["measured_spend"][w["id"]] == 5
    assert row["measured_spend"][month["id"]] == 15  # Same call, different dated allowance.
    saved = state["programs"]["[ap:EXAMPL]"]
    assert saved["credit_units"][w["id"]] == pytest.approx(saved["credit_rates"][w["id"]] * 6 - 5)
    assert saved["credit_at_last_change"][w["id"]] == 0
    assert saved["cap_spend"][w["id"]] == 15 and saved["cap_spend"][month["id"]] == 15
    # Replay only the producer's next overlap, not an invented full-history feed.
    fixture["prices"]["priced_cells"] = [c for c in fixture["prices"]["priced_cells"]
                                        if c["timestamp"] >= now - loop.SPEND_OVERLAP_SECONDS]
    fixture["now"] += 900
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert record["problem"]["programs"][0]["measured_spend"] == {}
    assert state["programs"]["[ap:EXAMPL]"]["cap_spend"][w["id"]] == 15


@pytest.mark.parametrize("elapsed_since_reset,known_width", [(0, True), (.125, True), (6, True), (6, False)])
def test_reset_discards_old_baseline_and_pre_reset_accrual(fixture, elapsed_since_reset, known_width):
    free_preferred(fixture)
    now = fixture["now"]
    w = fixture["windows"][0]
    reset = now - elapsed_since_reset * 3600
    w.update(used=0, resets_at=reset + w["seconds"])
    if not known_width:
        w["seconds"] = None
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPL]"]
    saved.update(lines=2, running_accounts=["chatgpt:personal"],
                 credit_units={w["id"]: 100}, credit_hours={w["id"]: 10},
                 credit_rates={w["id"]: 1}, credit_resets={w["id"]: reset},
                 credit_at_last_change={w["id"]: 10})
    pr = loop.build_problem(fixture["windows"], fixture["programs"], fixture["prices"], state, now)
    loop.update_credits(pr, state, {}, since=now - 36 * 3600)
    assert saved["credit_hours"][w["id"]] == pytest.approx(elapsed_since_reset)
    assert saved["credit_at_last_change"][w["id"]] == 0
    loop.apply_rules(pr, state)
    assert pr["programs"][0]["rule"]["lines"] == (3 if elapsed_since_reset >= 4 else 2)


def test_reset_without_width_retains_edge_for_late_old_call(fixture):
    free_preferred(fixture)
    now = fixture["now"]
    w = fixture["windows"][0]
    w.update(used=0, seconds=None, resets_at=now + 7 * 86400)
    state = seeded(fixture, running=True)
    state.pop("spend_cursor", None)   # a pre-engine state baselines the overlap once
    state["programs"]["[ap:EXAMPL]"].update(credit_resets={w["id"]: now - 900})
    pr = loop.build_problem(fixture["windows"], fixture["programs"], fixture["prices"], state, now)
    loop.update_credits(pr, state, {}, since=now - 3600)
    cells = [{
        "id": "late-old-period", "timestamp": now - 1000, "program": "[ap:EXAMPL]",
        "pool": "chatgpt:personal", "unit": "points", "cost": 10}]
    # The id-migrator baselines a pre-engine state once: that late old call is never selected.
    assert loop.unseen_priced_cells(cells, state, now + 60) == []


def test_reset_baseline_alone_never_causes_a_throttle_cut(fixture):
    free_preferred(fixture)
    now = fixture["now"]
    w = fixture["windows"][0]
    reset = now - 450
    w.update(used=0, resets_at=reset + w["seconds"])
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPL]"]
    saved.update(lines=2, running_accounts=["chatgpt:personal"],
                 credit_resets={w["id"]: reset}, credit_at_last_change={w["id"]: 10})
    pr = loop.build_problem(fixture["windows"], fixture["programs"], fixture["prices"], state, now)
    loop.update_credits(pr, state, {}, since=reset)
    assert saved["credit_hours"][w["id"]] == pytest.approx(.125)
    loop.apply_rules(pr, state)
    assert pr["programs"][0]["rule"]["lines"] == 2
    assert saved["credit_at_last_change"][w["id"]] == 0


@pytest.mark.parametrize("hours,old,closes", [(3, 2, False), (3.001, 2, True), (4, 4, False), (4, 5, False)])
def test_turn_measured_threshold_and_rising(fixture, hours, old, closes):
    free_preferred(fixture)
    duplicate_program(fixture)
    w = fixture["windows"][0]
    width_hours = w["seconds"] / 3600
    elapsed_hours = width_hours - (w["resets_at"] - fixture["now"]) / 3600
    w["used"] = .95 * w["limit"] * (elapsed_hours + hours) / width_hours
    state = seeded(fixture, running=True)
    state["programs"]["[ap:SECOND]"] = copy.deepcopy(state["programs"]["[ap:EXAMPL]"])
    for saved in state["programs"].values():
        saved["running_accounts"] = [w["account"]]
    state["pools"][w["account"]]["ahead_hours_last"] = old
    p, _ = problem(fixture, state)
    assert (w["account"] in p["programs"][1]["rule"]["hard"]) == closes
    assert not p["programs"][1]["rule"].get("pause")
    assert not p["programs"][0]["rule"].get("pause")


@pytest.mark.parametrize("basis", ["stale", "estimate"])
def test_stale_and_forecast_never_pause(fixture, basis):
    free_preferred(fixture)
    fixture["windows"][0].update(used=150, basis=basis, committed_p90=100)
    fixture["windows"][0]["pace"]["projected_percent_at_reset"] = {"h1": 99999, "h6": 99999, "h24": 99999}
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    assert not p["programs"][0]["rule"].get("pause")
    row = loop.greedy_fill(p)["programs"][0]
    assert row["state"] == "running"
    assert row["lines"] >= 1


@pytest.mark.parametrize("used,watch", [(89.999, False), (90, True)])
def test_window_watch_no_pause_no_increase(fixture, used, watch):
    free_preferred(fixture)
    w = copy.deepcopy(fixture["windows"][0])
    w.update(id="chatgpt:personal/5h", kind="rolling_5h", resets_at=None, seconds=18000, used=used)
    fixture["windows"].append(w)
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    assert bool(p["programs"][0]["rule"]["watch"]) == watch
    assert not p["programs"][0]["rule"].get("pause")
    fixture["windows"][0]["used"] = 95
    p, _ = problem(fixture, state)
    assert bool(p["programs"][0]["rule"]["watch"]) == watch


@pytest.mark.parametrize("commit,closes", [(0, False), (.001, True)])
def test_hard_cap_at_one_hundred_not_ninety_five(fixture, commit, closes):
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPL]"]["running_accounts"] = [fixture["windows"][0]["account"]]
    fixture["prices"]["committed_p90"][fixture["windows"][0]["id"]] = commit
    p, _ = problem(fixture, state)
    assert any(item["reason"] == "hard_cap" for item in
               p["programs"][0]["rule"].get("closed_routes", {}).values()) == closes
    assert not p["programs"][0]["rule"].get("pause")


def test_program_cap_and_halt(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    fixture["programs"]["programs"][0]["cap"] = {"chatgpt": 5}
    state["programs"]["[ap:EXAMPL]"]["cap_spend"] = {fixture["windows"][0]["id"]: 5}
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["pause"] == "cap"
    fixture["programs"]["programs"][0]["cap"] = None
    state["programs"]["[ap:EXAMPL]"]["state"] = "halted"
    p, _ = problem(fixture, state)
    assert p["programs"][0]["rule"]["pause"] == "halt"


def test_two_unfilled_looks_and_one_start_per_pool(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    state = seeded(fixture)
    for pool in state["pools"].values():
        pool["unfilled_looks"] = 0
    p, _ = problem(fixture, state)
    assert not any(r["state"] == "starting" for r in loop.greedy_fill(p)["programs"])
    p, _ = problem(fixture, state)
    rows = loop.greedy_fill(p)["programs"]
    assert sum(r["state"] == "starting" for r in rows) == 1


def sweep_start_fixture(f):
    """Reduce the sweep's meters, retaining admitted alternatives and zero cells."""
    facts = typed_prices(json.loads(FIXTURE.with_name("sweep-start-0130.json").read_text()))
    f["now"], f["windows"] = facts["now"], facts["windows"]
    for w in f["windows"]:
        w["pace"] = {"projected_percent_at_reset": {
            "h1": w["lands"][0], "h6": w["lands"][0], "h24": w["lands"][1]}}
    p = f["programs"]["programs"][0]
    old_key = p["key"]
    p.update(key=facts["key"], program=facts["key"], words=facts["words"],
             hard=True, patience_hours=0)
    p["start"][1] = p["key"]
    seats = p["ladders"]["implementers"]["seats"]
    seats.append({"agent": "kimi31-max", "seat": "kimi-k3.1@max", "tier": "acceptable", "q": .8,
                  "routes": [{"agent": "kimi31-max", "pool": "kimi"}]})
    price = f["prices"]["programs"].pop(old_key)
    price["backlog_line_hours"] = None
    price["prices"] = {
        (s['seat'], "implementers"): {
            w["id"]: {"mean": .001 if s["routes"][0]["pool"] == w["pool"] else 0,
                      "p90": .001 if s["routes"][0]["pool"] == w["pool"] else 0, "label": "measured"}
            for w in f["windows"]} for s in seats}
    # The sweep's complete casts contain standing support choices whose option
    # draws no hours. Their zero-cost cells and non-Claude logins took slots too.
    for name, chosen in (("planning", seats[1]), ("reviews", seats[2])):
        p["ladders"][name] = {"roles": [name], "strict": False, "exposure": 1,
                              "seats": [copy.deepcopy(chosen)]}
        price["prices"][(chosen["seat"], name)] = copy.deepcopy(
            price["prices"][(chosen["seat"], "implementers")])
    f["prices"]["programs"][p["key"]] = price
    state = new_state()
    state["programs"][p["key"]] = {
        "state": "queued", "lines": 0, "seats": {}, "role_seats": {},
        "audit_level": "standard", "since": f["now"] - 86400}
    state["pools"] = {w["account"]: {"unfilled_looks": 1, "ahead_hours_last": 1000}
                      for w in f["windows"]}
    return p, state


@pytest.mark.parametrize("actionable", [False, True])
def test_sweep_start_closes_extras_only_on_its_positive_cost_accounts(fixture, actionable):
    _, state = sweep_start_fixture(fixture)
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    p["can_act"] = actionable
    room = loop.FillRoom(pr)
    row = loop.fill_program(pr, p, room)
    assert row["state"] == "starting" and row["logins"]["chatgpt"] == "work"
    assert any(cell["mean"] == 0 for cells in p["prices"].values() for cell in cells.values())
    assert all(sum(mu for mu, _ in room.own.get((p["key"], w["id"]), [])) == 0
               for w in pr["windows"] if w["pool"] != "chatgpt")
    available = loop.extras_pools(pr, room, [row])
    assert set(available) == ({"zai:main", "kimi:main"} if actionable else
                              {"chatgpt:work", "zai:main", "kimi:main"})


@pytest.mark.parametrize("same_account,first_actionable", [(False, True), (True, False), (True, True)])
def test_sweep_one_start_slot_is_account_local_and_actionable(fixture, same_account, first_actionable):
    _, state = sweep_start_fixture(fixture)
    pr, _ = problem(fixture, state)
    first = pr["programs"][0]
    first["can_act"] = first_actionable
    second = copy.deepcopy(first)
    second.update(key="[ap:SECOND]", program="[ap:SECOND]", words="second queue entry",
                  queue_place=2, can_act=True)
    second["start"][1] = second["key"]
    if not same_account:
        second["ladders"]["implementers"]["seats"] = [second["ladders"]["implementers"]["seats"][-1]]
    pr["programs"].append(second)
    rows = loop.greedy_fill(pr)["programs"]
    assert rows[0]["state"] == "starting"
    assert rows[1]["state"] == ("waiting" if same_account and first_actionable else "starting")


@pytest.mark.parametrize("mode,frozen,acting_on,expected", [
    ("dry_run", False, [], False), ("acting", True, ["*"], False),
    ("acting", False, ["another program"], False), ("acting", False, ["*"], True)])
def test_sweep_look_passes_start_actionability_to_the_shared_gate(fixture, tmp_path, monkeypatch,
                                                                mode, frozen, acting_on, expected):
    _, state = sweep_start_fixture(fixture)
    state.update(mode=mode, frozen=frozen, acting_on=acting_on)
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw:
                        {"exit_code": 0, "stdout": "LAUNCHED [ap:6MU3WV]", "stderr": ""})
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    p = record["problem"]["programs"][0]
    # Nonacting programs remain in the simulated fill, as before; only the
    # start slot and Extras gate change. No mixed-look admission policy is added.
    assert record["allocation"]["programs"][0]["state"] == "starting"
    needs = "\n".join(record["allocation"]["needs_you"])
    assert ("chatgpt:work:" in needs) is not expected
    assert p.get("can_act", True) is expected


def sweep_forced_fixture(f, constraint):
    facts = typed_prices(json.loads(FIXTURE.with_name("sweep-forced-0130.json").read_text()))
    f["now"] = facts["now"]
    free_preferred(f)
    watch = facts["window"]
    if constraint == "hard":
        watch["used"] = watch["limit"]
        watch["in_flight_p90"] = 1
    f["windows"].append(watch)
    p = f["programs"]["programs"][0]
    old_key = p["key"]
    p.update(key=facts["key"], program=facts["key"], words=facts["words"], hard=True, hold_lines=2)
    f["prices"]["programs"][p["key"]] = f["prices"]["programs"].pop(old_key)
    chosen = p["ladders"]["implementers"]["seats"][0]
    state = new_state()
    state["programs"][p["key"]] = {
        "state": "running", "lines": 1, "seats": {"implementers": [{**chosen, "lines": 1}]},
        "role_seats": {}, "audit_level": "standard", "logins": {"chatgpt": "personal"},
        "since": f["now"] - 60, "running_accounts": facts["running_accounts"],
        "last_steer_at": f["now"] - 60}
    state["pools"] = {w["account"]: {"ahead_hours_last": 1000} for w in f["windows"]}
    if state["programs"][p["key"]]["state"] == "running":
        observing(f, p["key"])
    return p, state


def sweep_keep_stable(row, p, problem):
    """Exercise behavior on the base too, not a new optional-argument error."""
    kwargs = {"windows": problem["windows"]} if "windows" in inspect.signature(loop.keep_stable).parameters else {}
    return loop.keep_stable(row, p, problem["language"]["defaults"], problem["now"], **kwargs)


@pytest.mark.parametrize("constraint", ["watch", "hard"])
def test_sweep_unused_forced_account_keeps_dwell(fixture, tmp_path, monkeypatch, constraint):
    _, state = sweep_forced_fixture(fixture, constraint)
    state.update(mode="acting", acting_on=["*"])
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw:
                        {"exit_code": 0, "stdout": "", "stderr": ""})
    record, after, _ = run_fixture(fixture, tmp_path, state=state)
    p, row = record["problem"]["programs"][0], record["allocation"]["programs"][0]
    assert p["rule"][constraint] == ["zai:main"]
    assert not p["rule"].get("pause")
    assert after["programs"][p["key"]]["lines"] == 1
    assert {"what": "the dwell holds this line", "applies_at": "next launch"} in row["changes"]
    assert not any(a["kind"] == "steer" for a in record["actions"])


@pytest.mark.parametrize("constraint", ["watch", "hard"])
def test_sweep_unused_forced_account_keeps_undo_pin(fixture, constraint):
    p, state = sweep_forced_fixture(fixture, constraint)
    saved = state["programs"][p["key"]]
    saved.update(pinned_until=fixture["now"] + 3600,
                 pinned_allocation=loop.allocation_fields(saved))
    pr, _ = problem(fixture, state)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["lines"] == 1 and "undo pins" in row["why"]


@pytest.mark.parametrize("constraint", ["watch", "hard"])
def test_sweep_unused_forced_account_keeps_seat_stand(fixture, constraint):
    _, state = sweep_forced_fixture(fixture, constraint)
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    p["rule"].update(watch=[], hard=[])
    cheap = p["ladders"]["implementers"]["seats"][1]
    p["current"].update(seats={"implementers": [{**cheap, "lines": 1}]}, logins={"zai": "main"},
                        running_accounts=[])
    p["running_accounts"] = ["zai:main"]
    p["rule"][constraint] = ["chatgpt:personal"]
    row = loop.row_template(p)
    row.update(seats={"implementers": [p["ladders"]["implementers"]["seats"][0]]},
               logins={"chatgpt": "personal"})
    sweep_keep_stable(row, p, pr)
    assert row["seats"] == p["current"]["seats"]


@pytest.mark.parametrize("constraint", ["watch", "hard"])
@pytest.mark.parametrize("relieves", [False, True])
def test_sweep_active_limit_lifts_stand_only_for_a_relieving_change(fixture, constraint, relieves):
    _, state = sweep_forced_fixture(fixture, constraint)
    pr, _ = problem(fixture, state)
    p, windows = pr["programs"][0], pr["windows"]
    p["rule"].update(watch=[], hard=[])
    p["rule"][constraint] = ["chatgpt:personal"]
    p["running_accounts"] = ["chatgpt:personal"]
    alternative = copy.deepcopy(p["ladders"]["implementers"]["seats"][0])
    alternative.update(agent="sol61-fast-xhigh", seat="gpt-6.1-sol-fast@xhigh")
    p["ladders"]["implementers"]["seats"].append(alternative)
    p["prices"][(alternative["seat"], "implementers")] = {
        windows[0]["id"]: {"mean": .05 if relieves else .2, "p90": .05 if relieves else .2,
                           "label": "measured"}}
    row = loop.row_template(p)
    row.update(lines=1, seats={"implementers": [alternative]}, logins={"chatgpt": "personal"})
    sweep_keep_stable(row, p, pr)
    assert row["seats"]["implementers"][0]["seat"] == (
        alternative["seat"] if relieves else p["current"]["seats"]["implementers"][0]["seat"])


@pytest.mark.parametrize("constraint", ["watch", "hard"])
def test_sweep_unrelated_limit_does_not_overwrite_a_pin(fixture, tmp_path, monkeypatch, constraint):
    p, state = sweep_forced_fixture(fixture, constraint)
    state.update(mode="acting", acting_on=["*"])
    saved = state["programs"][p["key"]]
    saved["last_steer_at"] = fixture["now"] - 3600
    pin = loop.allocation_fields(saved)
    saved.update(pinned_until=fixture["now"] + 3600, pinned_allocation=copy.deepcopy(pin))
    # A solver proposal need not have passed the greedy pin path. Test the
    # delivery owner's pin update independently, with unchanged seats.
    real_decide = loop.decide
    def proposal(problem, last, **kwargs):
        result = real_decide(problem, last, **kwargs)
        result["programs"][0]["lines"] = 2
        return result
    monkeypatch.setattr(loop, "decide", proposal)
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw:
                        {"exit_code": 0, "stdout": "", "stderr": ""})
    _, after, _ = run_fixture(fixture, tmp_path, state=state)
    assert after["programs"][p["key"]]["lines"] == 2
    assert after["programs"][p["key"]]["pinned_allocation"] == pin


@pytest.mark.parametrize("constraint", ["watch", "hard"])
def test_sweep_relieving_an_active_limit_updates_the_pin_at_once(fixture, tmp_path, monkeypatch, constraint):
    p, state = sweep_forced_fixture(fixture, constraint)
    p["patience_hours"] = 0
    state.update(mode="acting", acting_on=["*"])
    fault = fixture["windows"][-1]
    fault.update(id="chatgpt:personal/5h", account="chatgpt:personal", pool="chatgpt")
    saved = state["programs"][p["key"]]
    saved.update(pinned_until=fixture["now"] + 3600,
                 pinned_allocation=loop.allocation_fields(saved))
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw:
                        {"exit_code": 0, "stdout": "", "stderr": ""})
    record, after, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    assert any(a["kind"] == "steer" for a in record["actions"])
    assert after["programs"][p["key"]]["pinned_allocation"] == loop.delivered_fields(
        row, record["problem"]["programs"][0])
    assert row["state"] == "running"
    assert row["logins"].get("zai") == "main"


@pytest.mark.parametrize("reason", ["hard_cap", "turn"])
@pytest.mark.parametrize("active_on_fault", [False, True])
def test_sweep_closed_route_uses_active_accounts_without_pausing(fixture, reason, active_on_fault):
    facts = typed_prices(json.loads(FIXTURE.with_name("sweep-victim-0130.json").read_text()))
    fixture["now"] = facts["now"]
    free_preferred(fixture)
    fixture["windows"][0].update(id="chatgpt:work/weekly", account="chatgpt:work",
                                 resets_at=facts["now"] + 604800)
    fault = facts["window"]
    if reason == "turn":
        fault["committed_p90"] = 0
    fixture["windows"].append(fault)
    p = fixture["programs"]["programs"][0]
    # Both routes are admitted, but there are no observed running accounts.
    chosen = copy.deepcopy(p["ladders"]["implementers"]["seats"][0])
    chosen.update(agent="opus55-max", seat="claude-opus-5-5@max")
    chosen["routes"] = [{"agent": chosen["agent"], "pool": "claude"}]
    p["ladders"]["implementers"]["seats"].append(chosen)
    state = seeded(fixture, running=True)
    state["pools"] = {w["account"]: {"ahead_hours_last": 1000} for w in fixture["windows"]}
    if reason == "turn":
        state["pools"]["claude:personal"]["ahead_hours_last"] = 0
    selected = ({**chosen, "account": "claude:personal", "lines": 1} if active_on_fault else
                {**p["ladders"]["implementers"]["seats"][0], "account": "chatgpt:work", "lines": 1})
    state["programs"][p["key"]].update(
        seats={"implementers": [selected]},
        logins={"claude": "personal"} if active_on_fault else {"chatgpt": facts["login"]})
    pr, _ = problem(fixture, state)
    rule = pr["programs"][0]["rule"]
    assert not rule.get("pause")
    assert (rule.get("closed_routes", {}).get("claude:personal", {}).get("reason") == reason) is (
        active_on_fault or reason == "hard_cap")


@pytest.mark.parametrize("projected,expected", [(89.999, 2), (90, 0)])
def test_unfilled_threshold(fixture, projected, expected):
    fixture["windows"][1]["pace"]["projected_percent_at_reset"] = {"h1": projected, "h6": projected}
    p, state = problem(fixture)
    assert state["pools"]["zai:main"]["unfilled_looks"] == expected


def test_extras_only_when_no_queue_and_not_hard(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    row = loop.greedy_fill(p)["programs"][0]
    assert row["lines"] == 2
    assert row["why"].startswith("Extras")
    fixture["programs"]["programs"][0]["hard"] = True
    p, _ = problem(fixture, state)
    assert loop.greedy_fill(p)["programs"][0]["lines"] == 1


def recorded_debt_problem(fixture, name):
    """Keep the recorded debt, meters and cast, with only the relevant routes."""
    recorded = typed_prices(json.loads(FIXTURE.with_name(name).read_text()))
    fixture.update(now=recorded["now"], windows=recorded["windows"])
    template = fixture["programs"]["programs"][0]
    programs, state = [], new_state()
    for facts in recorded["programs"]:
        p = copy.deepcopy(template)
        p.update({k: facts[k] for k in
                  ("key", "program", "words", "queue_place", "class", "share", "patience_hours")})
        p["notes"] = facts.get("notes", [])
        p["start"] = None
        p["ladders"]["conductor"] = {
            "roles": ["Conductor"], "strict": True, "exposure": 1,
            "seats": [{"agent": "conductor", "seat": "claude-opus-5-5@xhigh",
                       "tier": "preferred", "q": 1, "routes": [{"agent": "conductor", "pool": "claude"}]}]}
        saved = {**copy.deepcopy(facts["current"]), "state": facts["state"],
                 "running_accounts": facts["running_accounts"],
                 "credit_hours": facts["credit_hours"], "credit_at_last_change": {}}
        saved["credit_rates"] = {w["id"]: p["share"] * max(
            0, loop.line_rate(w, fixture["now"], .95) or 0) for w in fixture["windows"]}
        state["programs"][p["key"]] = saved
        prices = copy.deepcopy(fixture["prices"]["programs"]["[ap:EXAMPL]"])
        prices["backlog_line_hours"] = None
        prices["prices"][("glm-5.3@max", "implementers")] = {
            w["id"]: {"mean": 3965, "p90": 8649, "label": "unmeasured"}
            for w in fixture["windows"] if w["pool"] == "zai"}
        prices["prices"][("claude-opus-5-5@xhigh", "conductor")] = {
            "claude:third/weekly": {"mean": .1913 if p["share"] == 1 else .04973,
                                    "p90": .4172 if p["share"] == 1 else .108455, "label": "prior"}}
        fixture["prices"]["programs"][p["key"]] = prices
        programs.append(p)
    fixture["programs"]["programs"] = programs
    fixture["prices"]["spend"] = {p["key"]: p["measured_spend"] for p in recorded["programs"]}
    pr = loop.build_problem(fixture["windows"], fixture["programs"], fixture["prices"],
                            state, fixture["now"])
    loop.apply_rules(pr, state)
    return pr, state


@pytest.fixture
def daemon_extras_problem(fixture):
    return recorded_debt_problem(fixture, "daemon-extras-0038.json")


@pytest.fixture
def recorded_why_problem(fixture):
    return recorded_debt_problem(fixture, "why-0115.json")


def test_recorded_0115_why_names_causal_accounts_without_changing_choices(recorded_why_problem):
    pr, _ = recorded_why_problem
    allocation = loop.greedy_fill(pr)
    rows = {r["key"]: r for r in allocation["programs"]}
    daemon, allocator = rows["[ap:GRC9YD]"], rows["[ap:MDQ6N8]"]
    assert daemon["state"] == allocator["state"] == "running"
    assert daemon["lines"] == 1 and allocator["lines"] == 2
    assert not daemon.get("extras_restored") and not allocator.get("extras_restored")
    assert "claude:third line-scaling credit is 4.21 h over its share" in daemon["why"]
    assert "zai:main line-scaling credit is 48.61 h over its share" in daemon["why"]
    assert "112.2–289.8% if recent burn continues (1 day – 6 h burn); tight" in daemon["why"]
    assert "15.8–16% if recent burn continues (1 day – 1 h / 6 h burn); free" in daemon["why"]
    assert "Extras cannot keep that line (claude:third: it has no unfilled room)" in daemon["why"]
    assert "unused zai:main room would cover only its own overrun, not claude:third" in daemon["why"]
    assert "chatgpt:personal line-scaling credit is 10.32 h over its share" in allocator["why"]
    assert "104.4–208.4% if recent burn continues (1 day – 6 h burn)" in allocator["why"]
    assert "loses a line" in daemon["why"] and "loses a line" in allocator["why"]
    for row in rows.values():
        assert not any(key in row["why"] for key in ("throttle_accounts", "credit_hours", "/weekly"))


def test_recorded_0115_reason_reaches_paragraph_steer_and_once_only_notes(recorded_why_problem):
    import oc_allocator_cockpit as cockpit
    pr, state = recorded_why_problem
    allocation = loop.greedy_fill(pr)
    allocation["notes"].extend(f"{p['words']}: {note}" for p in pr["programs"] for note in p["notes"])
    actions = []
    for row in allocation["programs"]:
        p = next(p for p in pr["programs"] if p["key"] == row["key"])
        loop.keep_stable(row, p, pr["language"]["defaults"], pr["now"])
        change = loop.change_for(row, p, pr["now"])
        assert change is not None
        text = loop.compose_steer(change)
        assert "why: " + row["why"] in text
        actions.append({"kind": "steer", "words": row["words"], "why": change["why"]})
    allocation["dry_run_paragraph"] = loop.plain_paragraph(allocation, actions, state)
    rendered = cockpit.render(allocation, state, pr)
    for row in allocation["programs"]:
        assert row["why"] in allocation["dry_run_paragraph"]
    assert "Unmapped role" not in "\n".join(line for line in rendered.splitlines() if line.startswith("  why:"))
    for p in pr["programs"]:
        roles = [note.removeprefix("Unmapped role ").split(":", 1)[0]
                 for note in p["notes"] if note.startswith("Unmapped role ")]
        if roles:
            grouped = (f"Note: {p['words']}: Unmapped {'role' if len(roles) == 1 else 'roles'} "
                       f"{', '.join(roles)}: keeps its cast as written (strict).\n")
            assert rendered.count(grouped) == 1
        for note in p["notes"]:
            if note.startswith("Unmapped role "):
                continue
            if note.startswith("Unpriced seat:"):
                # The cockpit groups selected seats with no price into one count, never one note per seat.
                assert "selected seats have no price at all" in rendered
                continue
            assert rendered.count(f"Note: {p['words']}: {note}\n") == 1
    assert "112.2 – 289.8% (1 day – 6 h burn)" in rendered
    assert "104.4 – 208.4% (1 day – 6 h burn)" in rendered


@pytest.mark.parametrize("balance,baseline,expected_lines,position,step", [
    (-8.75, -4.5, 1, "8.75 h over its share", "fell"),
    (7.25, 3, 3, "7.25 h in hand", "gained"),
    (2.75, 7, 1, "2.75 h in hand", "fell")])
def test_bucket_why_uses_actual_balance_not_hysteresis_band(fixture, balance, baseline,
                                                          expected_lines, position, step):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    fixture["windows"][0]["pace"]["projected_percent_at_reset"] = {"h1": 31, "h6": 55, "h24": 42}
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, running_accounts=["chatgpt:personal"], credit_hours={wid: balance},
        credit_rates={wid: 1}, credit_at_last_change={wid: baseline})
    pr, _ = problem(fixture, state)
    rule = pr["programs"][0]["rule"]
    assert rule["lines"] == expected_lines
    assert f"chatgpt:personal line-scaling credit is {position}" in rule["why"]
    assert f"its line-scaling credit {step} at least 4 h since the last lines change" in rule["why"]
    assert "31–55% if recent burn continues (1 h – 6 h burn)" in rule["why"]
    assert ("gains a line" if step == "gained" else "loses a line") in rule["why"]


@pytest.mark.parametrize("lines,balance", [(1, -4), (3, 4)])
def test_bucket_why_does_not_invent_a_step_at_existing_line_bounds(fixture, lines, balance):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    fixture["windows"][0]["pace"] = {}
    fixture["programs"]["programs"][0]["max_lines"] = 3
    state["programs"]["[ap:EXAMPL]"].update(
        lines=lines, running_accounts=["chatgpt:personal"], credit_hours={wid: balance},
        credit_rates={wid: 1}, credit_at_last_change={wid: 0})
    pr, _ = problem(fixture, state)
    rule = pr["programs"][0]["rule"]
    assert rule["lines"] == lines
    assert f"keeps {lines} {'line' if lines == 1 else 'lines'}" in rule["why"]
    assert "landing unknown" in rule["why"] and "lands landing" not in rule["why"]
    assert "loses a line" not in rule["why"] and "gains a line" not in rule["why"]


def test_recorded_daemon_debt_uses_extras_instead_of_a_cut(daemon_extras_problem):
    pr, state = daemon_extras_problem
    daemon = next(p for p in pr["programs"] if p["key"] == "[ap:GRC9YD]")
    assert daemon["rule"]["lines"] == 1  # The bucket pass still applies its original threshold.
    assert daemon["share"] == .5
    assert state["pools"]["zai:main"]["unfilled_looks"] == 1  # Extras need not wait for two looks.
    rows = {r["key"]: r for r in loop.greedy_fill(pr)["programs"]}
    row = rows[daemon["key"]]
    assert row["state"] == "running" and row["lines"] == 2
    assert row["seats"] == daemon["current"]["seats"]
    assert row["logins"] == daemon["current"]["logins"]
    assert row["why"].startswith("Extras:")
    assert "measured room" in row["why"]
    assert row["extras_accounts"] == ["zai:main"]
    # Ruling 1 also opens ChatGPT's own six-hour spare room, independently of z.ai.
    assert rows["[ap:MDQ6N8]"]["lines"] == 3
    assert rows["[ap:MDQ6N8]"]["extras_accounts"] == ["chatgpt:personal"]
    assert rows["[ap:MDQ6N8]"]["why"].startswith("Extras:")


def test_debt_extras_keep_the_current_cast_not_a_previous_refit(daemon_extras_problem):
    pr, _ = daemon_extras_problem
    daemon = next(p for p in pr["programs"] if p["key"] == "[ap:GRC9YD]")
    previous = copy.deepcopy(daemon["current"])
    previous.update(key=daemon["key"], state="running", seats={
        "implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]})
    allocation = loop.decide(pr, {"programs": [previous]})
    row = next(r for r in allocation["programs"] if r["key"] == daemon["key"])
    loop.keep_stable(row, daemon, pr["language"]["defaults"], pr["now"])
    assert row["lines"] == 2
    assert row["seats"] == daemon["current"]["seats"]
    assert row["logins"] == daemon["current"]["logins"]


@pytest.mark.parametrize("block", ["hard", "hold_lines", "busy_support", "watch", "hard_cap", "commitments", "unknown"])
def test_daemon_extras_do_not_override_other_rules(daemon_extras_problem, block):
    pr, state = daemon_extras_problem
    daemon = next(p for p in pr["programs"] if p["key"] == "[ap:GRC9YD]")
    if block == "hard":
        daemon["hard"] = True
    elif block == "hold_lines":
        daemon["hold_lines"] = 1
    elif block == "busy_support":
        state["programs"][daemon["key"]]["credit_hours"]["claude:third/weekly"] = -4
    elif block == "unknown":
        w = next(w for w in pr["windows"] if w["id"] == "zai:main/weekly")
        w["lands"], w["pace"] = None, {}
    else:
        w = next(w for w in pr["windows"] if w["id"] == "zai:main/5h")
        if block == "commitments":
            w["in_flight_p90"] = w["limit"] - w["used"] + 1
        else:
            w["used"] = w["limit"] * (.9 if block == "watch" else 1.01)
    loop.apply_rules(pr, state)
    row = next(r for r in loop.greedy_fill(pr)["programs"] if r["key"] == daemon["key"])
    assert row["lines"] == (0 if block in {"hard_cap", "commitments"} else 1)
    assert not row["why"].startswith("Extras:")


def test_near_line_pool_still_cuts_the_overrunning_program(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    w = fixture["windows"][0]
    w.update(used=95 * 150 / 168, resets_at=fixture["now"] + 18 * 3600)
    w["pace"]["projected_percent_at_reset"] = {"h1": 95, "h6": 95, "h24": 95}
    state = seeded(fixture, running=True)
    for p in fixture["programs"]["programs"]:
        state["programs"][p["key"]] = {
            "state": "running", "lines": 2, "audit_level": "standard",
            "running_accounts": [w["account"]], "credit_hours": {w["id"]: -4 if p["queue_place"] == 1 else 0},
            "credit_rates": {w["id"]: 1}, "credit_at_last_change": {},
            "seats": {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]},
            "logins": {"chatgpt": "personal"}}
    pr, _ = problem(fixture, state)
    assert loop.window_ahead(pr["windows"][0], pr["now"], .95) == pytest.approx(0)
    rows = {r["key"]: r for r in loop.greedy_fill(pr)["programs"]}
    assert rows["[ap:EXAMPL]"]["lines"] == 1
    assert "line-scaling credit fell" in rows["[ap:EXAMPL]"]["why"]
    assert rows["[ap:SECOND]"]["lines"] == 2


def test_usable_queue_gets_its_bucket_before_debt_extras(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, running_accounts=["chatgpt:personal"], credit_hours={wid: -4},
        credit_rates={wid: 1}, credit_at_last_change={wid: 0},
        seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]})
    pr, _ = problem(fixture, state)
    rows = {r["key"]: r for r in loop.greedy_fill(pr)["programs"]}
    assert rows["[ap:SECOND]"]["state"] == "starting"
    assert rows["[ap:EXAMPL]"]["lines"] == 1
    assert "line-scaling credit fell" in rows["[ap:EXAMPL]"]["why"]


def test_extras_use_queue_order_even_if_program_rows_are_reversed(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    state = seeded(fixture, running=True)
    for p in fixture["programs"]["programs"]:
        state["programs"][p["key"]] = {
            "state": "running", "lines": 1, "audit_level": "standard",
            "running_accounts": ["chatgpt:personal"], "logins": {"chatgpt": "personal"},
            "seats": {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]}}
    # Only one account has unfilled room. One ordinary Extras offer goes to
    # the first program in the queue, not the first serialized program row.
    fixture["windows"][1]["pace"] = {}
    pr, _ = problem(fixture, state)
    pr["programs"].reverse()
    rows = {r["key"]: r for r in loop.greedy_fill(pr)["programs"]}
    assert rows["[ap:EXAMPL]"]["lines"] == 2
    assert rows["[ap:SECOND]"]["lines"] == 1


def test_restored_cast_is_reserved_before_any_new_extras_line(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    w = fixture["windows"][0]
    w["resets_at"] = fixture["now"] + 24 * 3600
    fixture["windows"][1]["pace"] = {}
    state = seeded(fixture, running=True)
    for p in fixture["programs"]["programs"]:
        p["max_lines"] = 2
        p["ladders"]["implementers"]["seats"] = p["ladders"]["implementers"]["seats"][:1]
        fixture["prices"]["programs"][p["key"]]["backlog_line_hours"] = None
        fixture["prices"]["programs"][p["key"]]["prices"][("gpt-6.1-sol@xhigh", "implementers")][
            w["id"]].update(mean=1, p90=1)
        first = p["queue_place"] == 1
        state["programs"][p["key"]] = {
            "state": "running", "lines": 2 if first else 1, "audit_level": "standard",
            "running_accounts": [w["account"]], "logins": {"chatgpt": "personal"},
            "credit_hours": {w["id"]: -4 if first else 0}, "credit_rates": {w["id"]: 1},
            "seats": {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh",
                                       "lines": 2 if first else 1}]}}
    pr, _ = problem(fixture, state)
    assert pr["windows"][0]["paced_room"][0] == pytest.approx(23.75)
    rows = {r["key"]: r for r in loop.greedy_fill(pr)["programs"]}
    assert rows["[ap:EXAMPL]"]["lines"] == 2
    assert rows["[ap:SECOND]"]["lines"] == 1  # Four total lines would cost 24, not 18.


@pytest.mark.parametrize("solver_wording", [False, True])
def test_restored_extras_credit_belongs_only_to_the_granted_account(fixture, tmp_path, monkeypatch, solver_wording):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["ladders"]["conductor"] = {
        "roles": ["Conductor"], "strict": True,
        "seats": [{"agent": "glm53sub-max", "seat": "glm-5.3@max", "q": 1,
                   "tier": "acceptable", "routes": [{"agent": "glm53sub-max", "pool": "zai"}]}]}
    used, other = (w["id"] for w in fixture["windows"])
    fixture["windows"][1]["pace"]["projected_percent_at_reset"] = {"h1": 95, "h6": 95}
    prices = fixture["prices"]["programs"][p["key"]]["prices"]
    prices[("gpt-6.1-sol@xhigh", "implementers")][used].update(mean=2, p90=2)
    prices["glm-5.3@max|conductor"] = {other: {"mean": 3, "p90": 3, "label": "measured"}}
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=[p["key"]])
    state["programs"][p["key"]].update(
        lines=2, running_accounts=["chatgpt:personal", "zai:main"],
        credit_hours={used: -4, other: -3}, credit_rates={used: 1, other: 1},
        credit_at_last_change={used: 0, other: 0},
        seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}],
               "conductor": {"agent": "glm53sub-max", "seat": "glm-5.3@max"}},
        logins={"chatgpt": "personal", "zai": "main"})
    state["programs"][p["key"]]["credit_rates"] = {
        w["id"]: p["share"] * loop.line_rate(w, fixture["now"], .95) for w in fixture["windows"]}
    if solver_wording:
        original = loop.decide
        def decide(*args, **kwargs):
            answer = original(*args, **kwargs)
            answer["decider"] = "solver"
            for row in answer["programs"]:
                row["why"] = "The solver chose its plan; " + row["why"]
            return answer
        monkeypatch.setattr(loop, "decide", decide)
    record, after, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    assert row["lines"] == 2 and row["extras_accounts"] == ["chatgpt:personal"]
    rates = after["programs"][p["key"]]["extras_rates"]
    assert rates[used] > 0
    assert other not in rates  # Its support bucket was not granted Extras.
    assert record["actions"] == []  # Keeping the cast sends no steer.


@pytest.mark.parametrize("row_state", ["running", "starting"])
def test_integration4_preview_solver_row_never_advises_a_login(fixture, monkeypatch, row_state):
    pr, _ = problem(fixture)
    actual = {**loop.row_template(pr["programs"][0]), "state": row_state, "lines": 1,
              "logins": {"chatgpt": "personal"}}
    preview = {**copy.deepcopy(actual), "key": "[ap:PREVIW]", "preview_only": True,
               "logins": {"chatgpt": "work", "claude": "third"}}
    answer = {"schema": "seat-allocation/2", "decider": "solver", "programs": [preview, actual]}
    original = importlib.import_module
    monkeypatch.setattr(importlib, "import_module", lambda name: types.SimpleNamespace(
        solve=lambda *a, **kw: answer) if name == "oc_allocator_plan" else original(name))
    fresh = {}
    assert loop.decide(pr, None, fresh_logins=fresh) is answer
    assert fresh == {actual["key"]: {"chatgpt": "personal"}}


def test_the_change_dictionary_is_the_one_authority_for_a_steer():
    import engine.alloc.render as render
    change = {"verb": "run", "program": "[ap:EXAMPL]", "words": "conversation view",
              "why": "ordinary sets its bucket; flexible admits acceptable seats",
              "look": "2026-11-16 15:45", "lines": 3, "held_by_dan": True,
              "seats": {"implementer, quick worker": [{"agent": "sol61-xhigh", "lines": 2},
                                                      {"agent": "glm53sub-max", "lines": 1}]},
              "audit_level": "standard", "conductor": "opus55-max",
              "sensitive": {"pieces": ["U07", "piece · why: exact ✓"]}}
    directive, seats = loop._directive_from_change(change, "look-1")
    text = loop.compose_steer(change)
    rendered = render.compose_steer(directive, seats)
    suffix = " sensitive: " + json.dumps(change["sensitive"], ensure_ascii=True, sort_keys=True,
                                         separators=(",", ":"))
    assert text == rendered.replace("able seats\n", "able seats" + suffix + "\n")
    assert "lines: 3" in text and "lines: held by Dan" in text
    assert "audit: standard" in text
    assert "U07" in text


def test_fix20_sensitive_only_change_reaches_the_steer(fixture):
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    row = {**loop.row_template(p), **copy.deepcopy(p["current"]), "state": "running",
           "why": "A named piece is sensitive.",
           "sensitive": {"pieces": ["U07"], "ladders": {}, "audit_level": "thorough"}}
    change = loop.change_for(row, p, pr["now"])
    assert change is not None and change["sensitive"] == row["sensitive"]
    assert "sensitive:" in loop.compose_steer(change)
    p["current"].update(loop.delivered_fields(row, p))
    assert loop.change_for(row, p, pr["now"] + 900) is None


@pytest.mark.parametrize("deepseek_first", [False, True])
def test_fix20_solver_preserves_shared_room_for_glm(fixture, deepseek_first):
    pytest.importorskip("highspy")
    import oc_allocator_compile as compiler
    import oc_allocator_plan as planner
    pr = shared_pool_fixture(fixture, deepseek_first)
    pr["language"] = copy.deepcopy(compiler.LANGUAGE)
    answer = planner.solve(pr, time_limit=30)
    assert answer.get("schema") == "seat-allocation/2", answer
    rows = {r["key"]: r for r in answer["programs"]}
    assert rows["[ap:EXAMPL]"]["lines"] == rows["[ap:SECOND]"]["lines"] == 3
    assert rows["[ap:EXAMPL]"]["logins"] == {"shared": "main"}
    assert rows["[ap:SECOND]"]["logins"].get("deepseek_only") == "main"
    assert "shared" not in rows["[ap:SECOND]"]["logins"]


def test_dwell_and_payback(fixture):
    free_preferred(fixture)
    p, _ = problem(fixture, seeded(fixture, running=True))
    p = p["programs"][0]
    old = {"implementers": [{"agent": "glm53sub-max", "seat": "glm-5.3@max", "lines": 1}]}
    p["current"].update(seats=old, audit_level="standard", since=fixture["now"] - 6 * 3600 + 1)
    row = loop.row_template(p)
    row["seats"] = {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]}
    assert loop.keep_stable(copy.deepcopy(row), p, fixture["programs"]["language"]["defaults"],
                            fixture["now"])["seats"] == old
    p["current"]["since"] -= 1
    assert loop.keep_stable(copy.deepcopy(row), p, fixture["programs"]["language"]["defaults"],
                            fixture["now"])["seats"] != old
    cfg = {**fixture["programs"]["language"]["defaults"], "kappa_line_hours": 1.2}
    assert loop.keep_stable(copy.deepcopy(row), p, cfg, fixture["now"])["seats"] == old


@pytest.mark.parametrize("mode,frozen,acting_on,expected", [
    ("dry_run", False, [], 0), ("acting", True, ["*"], 0),
    ("acting", False, ["[ap:EXAMPL]"], 1), ("acting", False, ["*"], 2),
])
def test_modes_no_external_actions_outside_grant(fixture, tmp_path, monkeypatch,
                                                mode, frozen, acting_on, expected):
    free_preferred(fixture)
    duplicate_program(fixture)
    fixture["running"]["sessions"] = [
        {"sid": "s1", "program": "[ap:EXAMPL]", "seat_role": "implementer"},
        {"sid": "s2", "program": "[ap:SECOND]", "seat_role": "implementer"}]
    fixture["running"]["chatgpt_active"] = "work"
    state = seeded(fixture, running=True)
    state["programs"]["[ap:SECOND]"] = copy.deepcopy(state["programs"]["[ap:EXAMPL]"])
    state.update(mode=mode, frozen=frozen, acting_on=acting_on)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append((args, text)) or
                        (manager_result() if args[0] == "steer" else command_result(CHATGPT_OUTCOMES[0][0])))
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    program_actions = [a for a in record["actions"] if a["kind"] == "steer" and a.get("attempted")]
    assert len(program_actions) == expected
    assert all(a.get("receipt", {}).get("delivery_state") in ("pending", "delivered")
               for a in program_actions)
    assert sum("--manager" in c[0] for c in calls) == 1
    assert sum(c[0][0] == "chatgpt_accounts" for c in calls) == int(mode == "acting" and not frozen)
    assert len({a["key"] for a in record["actions"]}) == len(record["actions"])
    assert saved["mode"] == mode
    if mode == "dry_run" or frozen:
        assert "login recommendation went to the Manager" in record["paragraph"]
        assert all("--manager" in c[0] for c in calls)
    assert "why:" in cockpit


def read_json(path):
    return json.loads(path.read_text())


def login_fixture(f, pool="claude", *, two=False):
    """Real build/fill inputs; the selected login is not a pool capacity cap."""
    p = f["programs"]["programs"][0]
    model, agent = (("claude-opus-5-5", "opus55-xhigh") if pool == "claude" else
                    ("gpt-6.1-sol", "sol61-xhigh"))
    target = "third" if pool == "claude" else "work"
    seat = {"agent": agent, "seat": model + "@xhigh", "tier": "preferred", "q": 1,
            "rating": 1, "routes": [{"agent": agent, "pool": pool}]}
    p.update({"class": "critical", "share": 1, "patience_hours": 12, "max_lines": 1})
    p["ladders"] = {"implementers": {"roles": ["implementer"], "seats": [seat]}}
    template = copy.deepcopy(f["windows"][0])
    f["windows"] = [
        {**template, "id": f"{pool}:{label}/weekly", "account": f"{pool}:{label}",
         "pool": pool, "used": 10, "resets_at": f["now"] + hours * 3600,
         "reserve_per_day": 0, "pace": {"projected_percent_at_reset": {"h1": 50, "h6": 50}}}
        for label, hours in ((target, 24), ("personal", 96))]
    if pool == "chatgpt":
        # A fleet move needs a physical threshold, not an earlier expiry alone.
        next(w for w in f["windows"] if w["account"] == "chatgpt:personal")["used"] = 95
    priced = f["prices"]["programs"][p["key"]]
    priced.update(backlog_line_hours=None, prices={(seat["seat"], "implementers"): {
        w["id"]: {"mean": .1, "p90": .1, "label": "measured"} for w in f["windows"]}})
    if two:
        duplicate_program(f)
    state = seeded(f, running=True)
    state.update(mode="acting", acting_on=["[ap:EXAMPL]"])
    for row in f["programs"]["programs"]:
        state["programs"][row["key"]] = {
            "state": "running", "lines": 1, "seats": {"implementers": [
                {"agent": agent, "seat": seat["seat"], "lines": 1}]},
            "role_seats": {}, "audit_level": "standard", "since": f["now"] - 86400}
    f["running"]["sessions"] = [
        {"sid": "s" + str(i), "program": row["key"], "seat_role": "implementer",
         "agent": agent, "model": model + "#xhigh", "pool": f"{pool}:{target}"}
        for i, row in enumerate(f["programs"]["programs"])]
    f["running"]["claude_default_for_new_work" if pool == "claude" else "chatgpt_active"] = "personal"
    return state, target


def command_result(data=None, *, code=0, stdout=None, timed_out=False):
    return {"exit_code": code, "stdout": json.dumps(data) if stdout is None else stdout,
            "stderr": "", "error": None, "timed_out": timed_out}


def manager_result():
    return command_result(stdout=(
        "sid: cc-manager\n----------\nSeat allocator writes: notice\n----------\n"
        "✅ delivered: Claude received message msg_login_notice\n"), code=0)


def pool_login_fixture(fixture):
    data = typed_prices(json.loads(FIXTURE.with_name("pool-login-2227.json").read_text()))
    pr, _ = problem(fixture)
    pr.update(now=data["now"], periods=[{"start": data["now"], "end": data["period_end"]}],
              windows=copy.deepcopy(data["windows"]), programs=[])
    for source in data["standing"]:
        seat = {"agent": "conductor", "seat": "claude-opus-5-5@xhigh",
                "tier": "preferred", "q": 1, "routes": [{"agent": "conductor", "pool": "claude"}]}
        pr["programs"].append({
            "key": source["key"], "state": "running", "credit_hours": {"claude:third/weekly": source["credit_hours"]},
            "current": {"lines": source["lines"], "audit_level": "standard", "logins": {"claude": "third"},
                        "seats": {"conductor": {"agent": seat["agent"], "seat": seat["seat"]}}},
            "ladders": {"conductor": {"roles": ["Conductor"], "seats": [seat]}},
            "overhead_seat_hours_per_hour": {"conductor": 1},
            "prices": {(seat["seat"], "conductor"): {"claude:third/weekly": {
                "mean": source["mean"], "p90": source["p90"], "label": "prior"}}}})
    return pr, data


def planned_login_allocation(fresh, mode):
    """Supply a positive period-zero plan, not unacted pool-selection advice."""
    return {"mode": mode, "decider": "solver", "notes": [], "needs_you": [],
            "programs": [{"key": key, "state": "running", "lines": 1, "logins": logins}
                         for key, logins in fresh.items()],
            "solver": {"forecasts": {key: [{"seat_hours": {
                "implementers": {f"seat|{pool}:{label}": .1 for pool, label in logins.items()}}}]
                for key, logins in fresh.items()}}}


def login_switch_call(record, path, pr, running, state, history, last, fresh, hard, **kwargs):
    """perform_login_switches inside one live Allocator, with the look's pre-decide snapshot."""
    import itertools
    from engine.alloc import Allocator
    with Allocator.open() as write:
        snapshot = loop._look_snapshot(write, pr)
        slots = itertools.count()
        return loop.perform_login_switches(
            record, path, pr, running, state, history, last, fresh, hard, write=write,
            look_id="look:" + Path(path).stem, snapshot=snapshot, next_slot=lambda: next(slots),
            now=pr["now"], **kwargs)


def run_pool_login_decision(pr, data, tmp_path, monkeypatch, *, mode="dry_run", frozen=False):
    state = new_state()
    state.update(mode=mode, frozen=frozen, acting_on=["*"] if mode == "acting" else [])
    record = {"look": pr["now"], "actions": [], "allocation":
              planned_login_allocation(data["fresh_logins"], "frozen" if frozen else mode)}
    calls = []
    def invoke(args, text=""):
        calls.append((args, text))
        if args[0] == "steer":
            return manager_result()
        payload = copy.deepcopy(CLAUDE_OUTCOMES[0][0] if args[0] == "claude_accounts" else CHATGPT_OUTCOMES[0][0])
        if args[0] == "claude_accounts":
            payload["account"]["label"] = args[2]
        else:
            payload["label"] = args[2]
        return command_result(payload)
    monkeypatch.setattr(loop, "_launch", invoke)
    spawn(monkeypatch, invoke)
    login_switch_call(record, tmp_path / "look.json", pr, data["running"], state,
                      [], {}, data["fresh_logins"], set())
    flush_settled_notices(record, tmp_path / "look.json", state)
    return record, calls


@pytest.mark.parametrize("case", ["manager readings", "exact sidecar"])
def test_plan_selector_follows_personal_despite_earlier_third_room(fixture, tmp_path, monkeypatch, case):
    pr, data = pool_login_fixture(fixture)
    if case == "manager readings":
        pr["now"] = 1794868500
        pr["periods"][0]["start"] = pr["now"]
        for w in pr["windows"]:
            w["paced_room"] = [loop.paced_room(w, data["period_end"], pr["now"], .95)]
            if w["id"] == "claude:third/weekly":
                w["lands"] = [76, 76]
            elif w["id"] == "claude:personal/weekly":
                w["lands"] = [116, 116]
    record, calls = run_pool_login_decision(pr, data, tmp_path, monkeypatch)
    assert len(calls) == 1
    notes = "\n".join(record["allocation"]["notes"])
    assert "new Claude work third → personal" in notes
    assert loop.login_reset(loop.epoch("2026-11-22T07:00:00Z")) in notes
    assert "ChatGPT stays on personal" in notes
    assert loop.login_reset(loop.epoch("2026-11-22T06:32:18Z")) in notes
    assert "period-0 plan selects claude:personal" in notes


@pytest.mark.parametrize("case", ["selected is empty", "earlier room exists"])
@pytest.mark.parametrize("pool", ["claude", "chatgpt"])
@pytest.mark.parametrize("mode", ["dry_run", "acting"])
def test_plan_selector_switches_to_decided_login_with_true_why(fixture, tmp_path, monkeypatch, case, pool, mode):
    pr, data = pool_login_fixture(fixture)
    pr["programs"] = []
    if pool == "claude":
        selected, target = ("third", "personal") if case == "selected is empty" else ("work", "third")
    else:
        selected, target = ("personal", "work") if case == "selected is empty" else ("work", "personal")
    field = "claude_default_for_new_work" if pool == "claude" else "chatgpt_active"
    data["running"][field] = selected
    data["fresh_logins"] = {"planned work": {pool: target}}
    if case == "selected is empty" or pool == "chatgpt":
        w = next(w for w in pr["windows"] if w["account"] == f"{pool}:{selected}" and loop.dated(w))
        w["used"], w["paced_room"] = (100 if case == "selected is empty" else 95), [0]
    record, calls = run_pool_login_decision(pr, data, tmp_path, monkeypatch, mode=mode)
    assert len(calls) == (2 if mode == "acting" else 1)
    assert calls[-1][0][0:2] == ["steer", "--manager"]
    if mode == "acting":
        assert calls[0][0][0:3] == [pool + "_accounts", "use", target]
        assert record["actions"][0]["outcome"]["status"] == "switched"
    notice = next(a for a in record["actions"] if a["kind"] == "login_notice")
    assert notice["pool"] == pool and notice["target"] == target
    assert f"{selected} → {target}" in notice["text"]
    assert ("fleet work" if pool == "chatgpt" else "pool room") in notice["why"]
    assert "resets at " + loop.login_reset(next(
        w["resets_at"] for w in pr["windows"] if w["account"] == f"{pool}:{target}" and loop.dated(w))) in notice["why"]
    assert ("hard cap" if case == "selected is empty" else
            "95% line" if pool == "chatgpt" else "period-0 plan") in notice["why"]
    assert notice["why"] in notice["text"]


def test_plan_selector_requires_fresh_program_work(fixture, tmp_path, monkeypatch):
    pr, data = pool_login_fixture(fixture)
    pr["programs"], data["fresh_logins"] = [], {}
    data["running"]["claude_default_for_new_work"] = "personal"
    record, calls = run_pool_login_decision(pr, data, tmp_path, monkeypatch)
    assert calls == [] and record["actions"] == []
    assert record["login_comparisons"]["claude"]["target"] is None


@pytest.mark.parametrize("constraint", ["aim room", "standing mean", "commitment", "in flight",
                                       "reserve", "watch", "another dated window"])
def test_reference_pool_reading_retains_each_native_constraint(fixture, tmp_path, monkeypatch, constraint):
    pr, data = pool_login_fixture(fixture)
    data["fresh_logins"] = {"wrong advice": {"claude": "third"}}
    w = next(w for w in pr["windows"] if w["id"] == "claude:third/weekly")
    if constraint == "aim room":
        w["used"] = .95 * w["limit"] - loop.reserve(w, pr["now"])
    elif constraint == "standing mean":
        booked = loop.FillRoom(pr).used[w["id"]]
        w["used"] = .95 * w["limit"] - loop.reserve(w, pr["now"]) - booked / 2
    elif constraint == "commitment":
        w["committed_p90"] = 100
    elif constraint == "in flight":
        w["in_flight_p90"] = 100
    elif constraint == "reserve":
        w["reserve_per_day"] = 100
    elif constraint == "watch":
        pr["windows"].append({**w, "id": "claude:third/5h", "kind": "rolling_5h",
                              "used": 90, "paced_room": [None], "seconds": 18000,
                              "reserve_per_day": 0, "in_flight_p90": 0, "committed_p90": 0})
    else:
        pr["windows"].append({**w, "id": "claude:third/monthly", "kind": "monthly", "used": 95})
    targets, readings = loop.pool_login_targets(pr)
    assert targets["claude"] == "personal"
    assert not readings["claude:third"]["available"]
    reason = readings["claude:third"]["reason"]
    assert ("window watch" if constraint == "watch" else
            "hard cap" if constraint in {"commitment", "in flight", "reserve", "another dated window"} else
            "pool room to its 95% line") in reason


def ruling2_fixture(fixture, used=91, scope="model:Fable"):
    """Line A's display-name allowance beside canonical Fable and Opus seats."""
    free_preferred(fixture)
    weekly = copy.deepcopy(fixture["windows"][0])
    weekly.update(id="claude:third/weekly", account="claude:third", pool="claude", used=0)
    allowance = {**weekly, "id": "claude:third/weekly:fable", "scope": scope, "model": "Fable",
                 "used": used, "source_id": "weekly:fable"}
    fixture["windows"] = [weekly, allowance]
    p = fixture["programs"]["programs"][0]
    p.update(patience_hours=0, hard=True)
    seats = []
    for model in ("claude-opus-5-5", "claude-fable-5-2"):
        seats.append({"agent": model, "seat": model + "@max", "tier": "preferred", "q": 1,
                      "rating": 1, "routes": [{"agent": model, "pool": "claude"}]})
    p["ladders"]["implementers"]["seats"] = seats
    native = fixture["prices"]["programs"][p["key"]]
    native["backlog_line_hours"] = None
    native["prices"] = {(s["seat"], "implementers"): {
        w["id"]: {"mean": .001, "p90": .001, "label": "measured"}
        for w in fixture["windows"]} for s in seats}
    state = seeded(fixture, running=True)
    saved = state["programs"][p["key"]]
    saved.update(seats={"implementers": [{**seats[0], "lines": 2}]}, lines=2,
                 logins={"claude": "third"}, running_accounts=["claude:third"])
    return p, state, seats


@pytest.mark.parametrize("scope", ["model:Fable", "model:claude-fable-5-2", "product"])
def test_ruling2_watch_and_cap_leave_other_models_open(fixture, scope):
    _, state, seats = ruling2_fixture(fixture, scope=scope)
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    assert not loop.forced_accounts(p, pr["windows"])
    room = loop.FillRoom(pr)
    room.release(p)
    opus, fable = loop.routes_for(p, "implementers", pr["windows"])
    assert room.take(p, "implementers", opus, 1)[0]
    assert room.take(p, "implementers", fable, 1)[0]
    assert loop.pool_login_targets(pr)[0]["claude"] == "third"
    assert loop.pool_login_targets(pr, seat=seats[1]["seat"])[0]["claude"] == "third"
    assert loop.pool_login_targets(pr, seat=seats[0]["seat"])[0]["claude"] == "third"
    # An unrelated model can still increase, including through Extras.
    p["hard"] = False
    p["current"]["lines"] = 1
    p["current"]["seats"]["implementers"][0]["lines"] = 1
    p["rule"]["lines"] = 1
    assert loop.greedy_fill(pr)["programs"][0]["lines"] == 2
    fixture["windows"][1]["used"] = 100
    capped, _ = problem(fixture, state)
    assert not capped["programs"][0]["rule"].get("pause")
    assert loop.fill_program(capped, capped["programs"][0], loop.FillRoom(capped))["state"] == "running"


@pytest.mark.parametrize("replacement", [True, False])
def test_ruling2_capped_fable_uses_withdrawn_seat_path(fixture, replacement):
    compiled, state, seats = ruling2_fixture(fixture, used=100)
    saved = state["programs"][compiled["key"]]
    saved["seats"]["implementers"] = [{**seats[1], "lines": 2}]
    if not replacement:
        compiled["ladders"]["implementers"]["seats"] = seats[1:]
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    assert not p["rule"].get("pause")
    assert loop.forced_accounts(p, pr["windows"]) == {"claude:third"}
    row = loop.fill_program(pr, p, loop.FillRoom(pr))
    assert row["state"] == ("running" if replacement else "waiting")
    assert not any(s["seat"] == seats[1]["seat"] for s in row["seats"].get("implementers", []))
    if replacement:
        assert row["seats"]["implementers"][0]["seat"] == seats[0]["seat"]
        assert "next boundary" in row["why"]
    else:
        assert row["wait"]["reason"] == "hard_cap"


def test_ruling2_pool_wide_unpaced_watch_holds_every_model(fixture):
    _, state, _ = ruling2_fixture(fixture, used=0)
    fixture["windows"][0].update(used=91, kind="rolling_5h", resets_at=None, seconds=18000)
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    assert p["rule"]["watch"] == ["claude:third"]
    room = loop.FillRoom(pr)
    room.release(p)
    assert all(not room.take(p, "implementers", s, 1)[0]
               for s in loop.routes_for(p, "implementers", pr["windows"]))
    assert loop.pool_login_targets(pr)[0] == {}


def test_ruling2_product_cap_does_not_withdraw_another_pool_seat(fixture):
    compiled, state, seats = ruling2_fixture(fixture, used=0)
    product = {**fixture["windows"][0], "id": "kimi:main/monthly:code", "account": "kimi:main",
               "pool": "kimi", "scope": "product", "model": None, "kind": "monthly", "used": 100}
    fixture["windows"] = fixture["windows"][:1] + [product]
    kimi = {**seats[0], "seat": "kimi-k3.1@max", "agent": "kimi31-max",
            "routes": [{"agent": "kimi31-max", "pool": "kimi"}]}
    compiled["ladders"] = {
        "implementers": {"roles": ["implementer"], "seats": [kimi]},
        "conductor": {"roles": ["Conductor"], "seats": [seats[0]]}}
    saved = state["programs"][compiled["key"]]
    saved.update(seats={"implementers": [{**kimi, "lines": 2}], "conductor": seats[0]},
                 logins={"claude": "third", "kimi": "main"})
    price = fixture["prices"]["programs"][compiled["key"]]
    price["prices"] = {
        (seat["seat"], ladder): {w["id"]: {
            "mean": .001 if w["pool"] == pool else 0, "p90": .001 if w["pool"] == pool else 0,
            "label": "measured"} for w in fixture["windows"]}
        for ladder, seat, pool in [("implementers", kimi, "kimi"), ("conductor", seats[0], "claude")]}
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    assert loop.capped_assignments(p, p["current"], pr["windows"]) == {("ladder", "implementers")}
    room = loop.FillRoom(pr)
    room.release(p)
    conductor = loop.routes_for(p, "conductor", pr["windows"])[0]
    assert room.take(p, "conductor", conductor, 1)[0]


def ruling3_fixture(fixture, conductor_spend=6):
    compiled, state, seats = ruling2_fixture(fixture, used=0)
    fixture["windows"] = fixture["windows"][:1]
    w = fixture["windows"][0]
    w["resets_at"] = fixture["now"] + 95 * 3600
    compiled.update(share=1, max_lines=2)
    compiled["ladders"]["conductor"] = {"roles": ["Conductor"], "seats": [seats[0]]}
    price = fixture["prices"]["programs"][compiled["key"]]
    price["prices"][(seats[0]["seat"], "conductor")] = {
        w["id"]: {"mean": .001, "p90": .001, "label": "measured"}}
    saved = state["programs"][compiled["key"]]
    saved["seats"]["conductor"] = {**seats[0]}
    fixture["running"]["sessions"].append(
        {"sid": "live-ruling3-conductor", "program": compiled["key"], "role": "Conductor",
         "pool": w["account"]})
    saved.update(credit_hours={w["id"]: -8}, credit_units={w["id"]: -8},
                 credit_rates={w["id"]: 1}, credit_at_last_change={w["id"]: 0},
                 cap_spend={w["id"]: 8})
    state["last_look_at"] = fixture["now"]
    fixture["prices"].pop("spend", None)
    fixture["prices"]["priced_cells"] = []
    fixture["prices"]["overhead_history"] = [
        {"id": "old-conductor", "program": compiled["key"], "pool": w["account"], "unit": w["unit"],
         "timestamp": fixture["now"] - 3600, "cost": conductor_spend, "role": "Conductor",
         "seat": seats[0]["seat"]},
        {"id": "old-implementer", "program": compiled["key"], "pool": w["account"], "unit": w["unit"],
         "timestamp": fixture["now"] - 3600, "cost": 8 - conductor_spend, "role": "implementer",
         "seat": seats[0]["seat"]}]
    return compiled, state, w


def test_fix21_recovery_names_line_credit_and_separate_total_debt(fixture):
    example = json.loads((FIXTURE.parent.parent / "cockpit" / "row49-observations.json").read_text())[
        "allocator_balance"]
    compiled, state, w = ruling3_fixture(fixture)
    compiled["max_lines"] = example["lines"]
    saved = state["programs"][compiled["key"]]
    saved.update(lines=example["lines"], credit_hours={w["id"]: example["total_hours"]},
                 line_credit_hours={w["id"]: example["line_scaling_hours"]},
                 line_credit_at_last_change={w["id"]: 0},
                 overhead_seats={w["id"]: ["claude-opus-5-5@max"]})
    pr, _ = problem(fixture, state)
    rule = pr["programs"][0]["rule"]
    assert rule["lines"] == example["lines"] and not rule.get("pause")
    assert "line-scaling credit is 24 h in hand" in rule["why"]
    assert "total credit is 36.38 h over its share" in rule["why"]
    assert "line-scaling credit gained at least 4 h" in rule["why"]
    assert "keeps 3 lines" in rule["why"] and "its bucket gained" not in rule["why"]
    assert saved["credit_hours"][w["id"]] == example["total_hours"]
    assert saved["line_credit_hours"][w["id"]] == example["line_scaling_hours"]


@pytest.mark.parametrize("conductor_spend,lines", [(6, 2), (2, 1)])
def test_ruling3_only_scaling_spend_cuts_a_line(fixture, tmp_path, monkeypatch, conductor_spend, lines):
    compiled, state, w = ruling3_fixture(fixture, conductor_spend)
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    record, saved, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    assert row["lines"] == lines
    account = saved["programs"][compiled["key"]]
    assert account["credit_hours"][w["id"]] == -8
    assert account["cap_spend"][w["id"]] == 8
    assert account.get("line_credit_hours", {}).get(w["id"], conductor_spend - 8) == conductor_spend - 8
    needs = [s for s in record["allocation"]["needs_you"] if "line-independent spend" in s]
    assert len(needs) == (1 if lines == 2 else 0)
    if needs:
        margin = record["manager_notice_margins"]["manager:overhead:" + compiled["key"] + ":" + w["account"]]
        assert margin["new"] == pytest.approx(8 / fixture["programs"]["language"]["defaults"]["credit_hours"])
    if needs:
        assert all(s in needs[0] for s in (compiled["words"], w["account"], "claude-opus-5-5@max"))


@pytest.mark.parametrize("mode", ["dry_run", "acting"])
def test_ruling3_manager_notice_is_sessionless_once_per_changed_overrun(fixture, tmp_path, monkeypatch, mode):
    _, state, _ = ruling3_fixture(fixture)
    state.update(mode=mode, acting_on=["*"] if mode == "acting" else [])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append((args, text)) or manager_result())
    first, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1
    assert calls[0][0] == ["steer", "--manager", "--allocator", "--writes", "--file", "-", "--record"]
    assert "Recommendation in " + mode.replace("_", " ") in calls[0][1]
    assert first["actions"][0]["kind"] == "overhead_notice"
    if mode == "dry_run":
        assert "one Conductor spend recommendation" in first["paragraph"]
    fixture["now"] += 900
    _, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1
    changed = copy.deepcopy(first["problem"])
    changed["programs"][0]["rule"]["overhead_overruns"][0]["seats"] = ["claude-fable-5-2@max"]
    # The changed recommendation must name a current seat, not a retired one.
    changed["programs"][0]["current"]["seats"]["conductor"] = {
        "agent": "fable52-max", "seat": "claude-fable-5-2@max"}
    changed["programs"][0]["ladders"]["conductor"]["seats"] = [
        copy.deepcopy(changed["programs"][0]["ladders"]["implementers"]["seats"][1])]
    next_notice = {"look": fixture["now"] + 900, "actions": [],
                   "allocation": {"mode": mode, "needs_you": []}}
    loop.perform_overhead_notices(next_notice, tmp_path / "changed-notice.json", changed,
                                 loop.attempted_actions(tmp_path), loop.latest_record(tmp_path, state),
                                 running=fixture["running"], state=state,
                                 compiled_roots={p["key"]: p.get("program")
                                                 for p in fixture["programs"]["programs"]})
    flush_settled_notices(next_notice, tmp_path / "changed-notice.json", state,
                               loop.attempted_actions(tmp_path))
    assert len(calls) == 2 and "claude-fable-5-2@max" in calls[-1][1]


def test_ruling3_reconstructs_once_and_failed_program_warns(fixture, tmp_path, monkeypatch):
    compiled, state, _ = ruling3_fixture(fixture)
    history = fixture["prices"].pop("overhead_history")
    reads = []
    monkeypatch.setattr(loop, "read_priced_history", lambda a, b: reads.append((a, b)) or history)
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    _, state, _ = run_fixture(fixture, tmp_path, state=state)
    fixture["now"] += 900
    run_fixture(fixture, tmp_path, state=state)
    assert len(reads) == 1
    fresh = seeded(fixture, running=True)
    fresh["programs"][compiled["key"]].update(
        credit_hours={fixture["windows"][0]["id"]: -8},
        credit_units={fixture["windows"][0]["id"]: -8},
        credit_rates={fixture["windows"][0]["id"]: 1})
    monkeypatch.setattr(loop, "read_priced_history", lambda *a: (_ for _ in ()).throw(RuntimeError("fixture outage")))
    fixture["now"] += 900
    record, _, _ = run_fixture(fixture, tmp_path / "failed", state=fresh)
    assert any("reconstruction failed" in note and "baseline starts now" in note
               for note in record["allocation"]["notes"])


def test_ruling3_new_conductor_calls_still_debit_total_credit_and_cap(fixture, tmp_path, monkeypatch):
    compiled, state, w = ruling3_fixture(fixture)
    state["last_look_at"] = fixture["now"] - 900
    call = {**fixture["prices"]["overhead_history"][0], "id": "new-conductor",
            "cost": 1, "timestamp": fixture["now"] - 10}
    fixture["prices"]["priced_cells"] = [call]
    state["spend_cursor"] = {"started_at": None, "seen": {}}
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    _, after, _ = run_fixture(fixture, tmp_path, state=state)
    saved = after["programs"][compiled["key"]]
    assert saved["credit_units"][w["id"]] == pytest.approx(-8.75)
    assert saved["line_credit_units"][w["id"]] == pytest.approx(-1.75)
    assert saved["cap_spend"][w["id"]] == 9


def test_ruling3_conductor_only_debt_is_reported_before_the_throttle_band(fixture, tmp_path, monkeypatch):
    compiled, state, w = ruling3_fixture(fixture)
    state["programs"][compiled["key"]].update(
        credit_units={w["id"]: -3}, credit_hours={w["id"]: -3})
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["lines"] == 2
    assert sum("line-independent spend" in s for s in record["allocation"]["needs_you"]) == 1


def test_ruling3_overrun_names_the_current_conductor_not_historical_seats(fixture, tmp_path, monkeypatch):
    _, state, _ = ruling3_fixture(fixture)
    fixture["prices"]["overhead_history"][0]["seat"] = "old-conductor@max"
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    line = next(s for s in record["allocation"]["needs_you"] if "line-independent spend" in s)
    assert "claude-opus-5-5@max" in line and "old-conductor@max" not in line


def notice17_fixture(fixture):
    first, state, weekly = ruling3_fixture(fixture)
    first["words"] = "seat allocator"
    second = duplicate_program(fixture, "[ap:DAEMON]")
    second["words"] = "Daemon fixes"
    fixture["running"]["sessions"].append(
        {"sid": "live-notice17-daemon", "program": second["key"], "role": "Conductor",
         "pool": weekly["account"]})
    state["programs"][second["key"]] = copy.deepcopy(state["programs"][first["key"]])
    fixture["prices"]["overhead_history"] += [
        {**call, "id": call["id"] + "-daemon", "program": second["key"]}
        for call in list(fixture["prices"]["overhead_history"])]
    personal = {**weekly, "id": "claude:personal/weekly", "account": "claude:personal",
                "resets_at": fixture["now"] + 90 * 3600}
    fixture["windows"].append(personal)
    for price in fixture["prices"]["programs"].values():
        for cells in price["prices"].values():
            cells[personal["id"]] = copy.deepcopy(cells[weekly["id"]])
    fixture["running"]["claude_default_for_new_work"] = "third"
    return state


def notice17_calls(monkeypatch, *, switch=True):
    calls = []
    def invoke(args, text=""):
        if args[:2] == ["steer", "--manager"]:
            calls.append(text)
            return manager_result()
        if args[0] == "claude_accounts":
            if not switch:
                return command_result({"action": "default_only", "error": "transition in progress"},
                                      code=1)
            return command_result({"action": "default_only", "changed": True, "restarted": False,
                                   "account": {"label": args[2]}})
        return manager_result()
    monkeypatch.setattr(loop, "_launch", invoke)
    return calls


@pytest.mark.parametrize("mode", ["dry_run", "acting"])
@pytest.mark.parametrize("legacy_state", [False, True])
def test_notice17_one_batch_for_three_recommendations_then_silence(fixture, tmp_path, monkeypatch,
                                                                 mode, legacy_state):
    state = notice17_fixture(fixture)
    state.update(mode=mode, acting_on=["*"] if mode == "acting" else [])
    if legacy_state:
        state["last_manager_notice"] = {"id": "older individual notice", "at": fixture["now"] - 900}
    # Keep the login recommendation unresolved and unchanged. A confirmed
    # switch followed by an observed return now starts a real stand, whose
    # no-loss placement can legitimately clear the old recommendation.
    calls = notice17_calls(monkeypatch, switch=False)
    first, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1
    assert "third → personal" in calls[0]
    assert "seat allocator:" in calls[0] and "Daemon fixes:" in calls[0]
    assert calls[0].count("line-independent spend") == 2
    original_needs = [n for n in first["allocation"]["needs_you"] if "line-independent spend" in n]
    assert len(original_needs) == 2
    fixture["now"] += 900
    second, state, _ = run_fixture(fixture, tmp_path, state=state)
    # W6-Alloc WO-10 stores the credit snapshot taken at the steer (credit_at_change /
    # line_credit_at_change), so the next look replays the true change basis: the
    # line-independent overrun reads as cleared once instead of being re-observed.
    # That is one factual clear, never a repeat — the login recommendation is untouched
    # and the look after it is silent again.
    if mode == "acting":
        assert len(calls) == 2
        assert "Cleared:" in calls[1] and "New:" not in calls[1] and "Changed:" not in calls[1]
        assert "third → personal" not in calls[1]
        assert [n for n in second["allocation"]["needs_you"] if "line-independent spend" in n] == []
        fixture["now"] += 900
        run_fixture(fixture, tmp_path, state=state)
        assert len(calls) == 2, "a cleared recommendation is never resent, and no further batch is due"
    else:
        assert len(calls) == 1
        assert [n for n in second["allocation"]["needs_you"]
                if "line-independent spend" in n] == original_needs


def test_notice17_one_cleared_overrun_sends_only_that_diff(fixture, tmp_path, monkeypatch):
    state = notice17_fixture(fixture)
    calls = notice17_calls(monkeypatch)
    _, state, _ = run_fixture(fixture, tmp_path, state=state)
    calls.clear()
    daemon = state["programs"]["[ap:DAEMON]"]
    for field in ("credit_units", "credit_hours", "line_credit_units", "line_credit_hours"):
        daemon[field] = {wid: 1 for wid in daemon[field]}
    fixture["now"] += 900
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1
    assert "Cleared:" in calls[0] and "Daemon fixes:" in calls[0]
    assert "third → personal" not in calls[0] and "seat allocator:" not in calls[0]
    assert sum("line-independent spend" in n for n in record["allocation"]["needs_you"]) == 1
    fixture["now"] += 900
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1


@pytest.mark.parametrize("mode", ["dry_run", "acting"])
def test_notice17_later_kinds_share_order_independent_changed_and_cleared_sets(tmp_path, monkeypatch, mode):
    state, calls = new_state(), []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append((args, text)) or manager_result())
    def look(at, values):
        record = {"look": at, "actions": [], "allocation": {"mode": mode, "needs_you": []}}
        for key, text in values:
            loop.manager_notice(record, tmp_path / f"{at}.json",
                                {"id": key, "key": key, "kind": "future_notice", "text": text})
        flush_settled_notices(record, tmp_path / f"{at}.json", state)
        return record
    look(1, [("one", "First recommendation"), ("two", "Second recommendation")])
    look(2, [("two", "Second recommendation"), ("one", "First recommendation")])
    assert len(calls) == 1
    look(3, [("two", "Second recommendation"), ("one", "First recommendation changed")])
    assert len(calls) == 2 and "Changed:" in calls[-1][1]
    assert "First recommendation changed" in calls[-1][1] and "Second recommendation" not in calls[-1][1]
    look(4, [])
    look(5, [])
    assert len(calls) == 3 and "Cleared:" in calls[-1][1]
    assert all(args == ["steer", "--manager", "--allocator", "--writes", "--file", "-", "--record"]
               for args, _ in calls)


def test_notice17_crash_after_batch_recovers_attempted_set_without_sending_again(fixture, tmp_path, monkeypatch):
    state = notice17_fixture(fixture)
    calls = notice17_calls(monkeypatch)
    def crash(where):
        if where == "after_manager_notice":
            raise RuntimeError("fixture crash after batch")
    with pytest.raises(RuntimeError, match="fixture crash"):
        run_fixture(fixture, tmp_path, state=state, crash=crash)
    assert len(calls) == 1
    fixture["now"] += 60
    record, saved, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1
    assert len(saved["last_manager_notice"]["recommendations"]) == 3
    assert sum("line-independent spend" in n for n in record["allocation"]["needs_you"]) == 2


def test_notice17_failed_cleared_update_stays_visible_without_retry(tmp_path, monkeypatch):
    state, calls = new_state(), []
    def invoke(args, text=""):
        calls.append(text)
        return (manager_result() if len(calls) == 1 else
                command_result(stdout="REFUSED: no Manager is on duty; NOTHING SENT", code=1))
    monkeypatch.setattr(loop, "_launch", invoke)
    def look(at, active):
        record = {"look": at, "actions": [], "allocation": {"mode": "dry_run", "needs_you": []}}
        if active:
            loop.manager_notice(record, tmp_path / f"{at}.json",
                                {"id": "future", "key": "future", "kind": "future_notice",
                                 "text": "Future recommendation"})
        flush_settled_notices(record, tmp_path / f"{at}.json", state)
        return record
    look(1, True)
    look(2, False)
    repeat = look(3, False)
    assert len(calls) == 2
    assert any("no Manager is on duty" in line for line in repeat["allocation"]["needs_you"])


@pytest.mark.parametrize("kind,basis,reset,used", [
    ("rolling_5h", "measured", -1, 95), ("weekly", "stale", 86400, 100)])
def test_ruling4_stale_readings_warn_and_never_bind(fixture, tmp_path, monkeypatch, kind, basis, reset, used):
    free_preferred(fixture)
    fixture["windows"] = fixture["windows"][:1]
    stale = {**fixture["windows"][0], "id": "chatgpt:personal/old", "kind": kind,
             "basis": basis, "used": used, "resets_at": fixture["now"] + reset,
             "seconds": 18000 if kind == "rolling_5h" else 604800,
             "in_flight_p90": 20, "committed_p90": 20}
    fixture["windows"].append(stale)
    fixture["prices"]["in_flight_p90"][stale["id"]] = 20
    fixture["prices"]["committed_p90"][stale["id"]] = 20
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPL]"].update(
        lines=1, running_accounts=["chatgpt:personal"],
        credit_hours={stale["id"]: -100}, credit_rates={stale["id"]: 1})
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    assert not p["rule"]["watch"] and not p["rule"]["hard"]
    assert not p["rule"].get("pause") and p["rule"]["lines"] == 1
    room = loop.FillRoom(pr)
    assert room.take(p, "implementers", loop.routes_for(p, "implementers", pr["windows"])[0], 1)[0]
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    warnings = [n for n in record["allocation"]["notes"] if stale["id"] in n and "stale or past-reset" in n]
    assert len(warnings) == 1 and "no decision uses it" in warnings[0]


def test_ruling4_old_forecast_does_not_close_start_or_extras(fixture):
    free_preferred(fixture)
    fixture["windows"] = fixture["windows"][:1]
    w = fixture["windows"][0]
    w.update(basis="stale", used=100)
    w["pace"]["projected_percent_at_reset"] = {"h1": 200, "h6": 200, "h24": 200}
    fixture["windows"].append({**w, "id": "chatgpt:personal/monthly", "basis": "measured", "used": 0,
                               "pace": {"projected_percent_at_reset": {"h6": 50}}})
    pr, _ = problem(fixture)
    assert pr["programs"][0]["rule"]["start_pools"] == [w["account"]]
    pr["programs"][0]["start"] = None
    assert w["account"] in loop.extras_pools(pr, loop.FillRoom(pr), [])


def ruling5_fixture(fixture, *, queued=False):
    free_preferred(fixture)
    fixture["windows"] = fixture["windows"][:1]
    first = fixture["programs"]["programs"][0]
    first["ladders"]["implementers"]["seats"] = first["ladders"]["implementers"]["seats"][:1]
    first.update(hard=True, patience_hours=0)
    actual = duplicate_program(fixture, "[ap:ACTUAL]")
    actual.update(words="acting program", hard=False, max_lines=2)
    fixture["programs"]["seat_caps"] = {"chatgpt": 1 if queued else 2}
    state = seeded(fixture)
    state.update(mode="acting", acting_on=[actual["key"]])
    chosen = actual["ladders"]["implementers"]["seats"][0]
    state["programs"][actual["key"]] = {
        "state": "queued" if queued else "running", "lines": 0 if queued else 1,
        "seats": {} if queued else {"implementers": [{**chosen, "lines": 1}]},
        "role_seats": {}, "logins": {"chatgpt": "personal"}, "audit_level": "standard",
        "since": fixture["now"] - 86400}
    if not queued:
        observing(fixture, actual["key"])
    return state


def test_ruling5_mixed_preview_cannot_consume_acting_extras(fixture, tmp_path, monkeypatch):
    state = ruling5_fixture(fixture)
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    preview, actual = record["allocation"]["programs"]
    assert preview["state"] == "starting" and preview["lines"] == 1
    assert actual["lines"] == 2 and actual["why"].startswith("Extras:")
    assert preview.get("preview_only") is True
    assert record["allocation"]["headline"].startswith("1 running")


def test_ruling5_mixed_preview_leaves_start_capacity_and_slot_free(fixture, tmp_path, monkeypatch):
    state = ruling5_fixture(fixture, queued=True)
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert all(row["state"] == "starting" for row in record["allocation"]["programs"])
    real = [a for a in record["actions"] if a["kind"] == "start" and a.get("real_attempt")]
    assert len(real) == 1 and real[0]["key"] == "[ap:ACTUAL]"
    assert record["allocation"]["headline"].startswith("1 running")


def test_ruling5_all_dry_run_retains_its_shared_preview(fixture, tmp_path, monkeypatch):
    state = ruling5_fixture(fixture)
    state.update(mode="dry_run", acting_on=[])
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert not any(p.get("preview_only") for p in record["problem"]["programs"])
    preview, actual = record["allocation"]["programs"]
    assert preview["state"] == "starting" and actual["lines"] == 1
    assert record["allocation"]["headline"].startswith("2 running")
    assert not any(a.get("real_attempt") or a["kind"] == "steer" and a.get("attempted")
                   for a in record["actions"])


def test_pool_selector_forecast_and_bucket_debt_do_not_move_fleet(fixture, tmp_path, monkeypatch):
    pr, data = pool_login_fixture(fixture)
    data["fresh_logins"] = {"planned work": {"claude": "third", "chatgpt": "personal"}}
    for p in pr["programs"]:
        p["credit_hours"] = {w["id"]: -10000 for w in pr["windows"]}
    for w in pr["windows"]:
        w["lands"] = [1000, 1000]
    record, calls = run_pool_login_decision(pr, data, tmp_path, monkeypatch)
    assert calls == []
    assert "stays on third" in "\n".join(record["allocation"]["notes"])


def test_pool_selector_no_room_changes_nothing(fixture, tmp_path, monkeypatch):
    pr, data = pool_login_fixture(fixture)
    for w in pr["windows"]:
        if loop.dated(w):
            w["used"] = .95 * w["limit"] - loop.reserve(w, pr["now"]) + .01
    assert loop.pool_login_targets(pr)[0] == {}
    data["fresh_logins"] = {}  # The decider has no work on any login.
    record, calls = run_pool_login_decision(pr, data, tmp_path, monkeypatch)
    assert calls == [] and record["actions"] == []
    login_notes = [line for line in record["allocation"]["notes"]
                   if line.startswith(("New Claude work", "ChatGPT"))]
    assert len(login_notes) == 2
    assert all("no fresh period-0" in line for line in login_notes)


@pytest.mark.parametrize("mode", ["dry_run", "acting"])
def test_login_moves_recur_over_two_weeks_and_an_inside_week_round_trip(fixture, tmp_path, monkeypatch, mode):
    pr, data = pool_login_fixture(fixture)
    pr["programs"] = []
    pr["windows"] = [w for w in pr["windows"] if w["pool"] == "claude"]
    state = new_state()
    state.update(mode=mode, acting_on=["*"] if mode == "acting" else [])
    calls, history, notices = [], [], []
    def invoke(args, text=""):
        calls.append((args, text))
        if args[0] == "steer":
            notices.append(text)
            return manager_result()
        payload = copy.deepcopy(CLAUDE_OUTCOMES[0][0])
        payload["account"]["label"] = args[2]
        return command_result(payload)
    monkeypatch.setattr(loop, "_launch", invoke)
    spawn(monkeypatch, invoke)
    moves = [("third", "personal"), ("personal", "work"), ("work", "third")] * 2
    moves += [("third", "personal"), ("personal", "third"), ("third", "personal")]
    start = pr["now"]
    for index, (selected, target) in enumerate(moves):
        # Three distinct reset orders per week, then an in-week round trip.
        pr["now"] = start + (index // 3) * 7 * 86400 + (index % 3) * 86400
        for repeat in range(2):
            pr["now"] += repeat * 60
            pr["periods"] = [{"start": pr["now"], "end": pr["now"] + 21600}]
            order = [target] + [label for label in ("third", "personal", "work") if label != target]
            for w in pr["windows"]:
                w["resets_at"] = pr["now"] + (order.index(w["account"].split(":")[1]) + 1) * 86400
                w["paced_room"] = [loop.paced_room(w, pr["periods"][0]["end"], pr["now"], .95)]
            running = {"claude_default_for_new_work": selected, "chatgpt_active": None}
            fresh = {"planned work": {"claude": target}}
            record = {"look": pr["now"], "actions": [], "allocation": planned_login_allocation(fresh, mode)}
            path = tmp_path / "looks" / f"{index}-{repeat}.json"
            login_switch_call(record, path, pr, running, state, history, {}, fresh, set())
            flush_settled_notices(record, path, state, history)
            loop.atomic_json(path, record)
            history = loop.attempted_actions(tmp_path)
            state["last_look_at"] = pr["now"]
            assert len(notices) == index + 1
    assert len(notices) == len(moves)
    # The recovery view is bounded; the unchanged look projections retain every move.
    switches = [a for path in sorted((tmp_path / "looks").glob("*.json"))
                for a in loop.read_json(path)["actions"] if a["kind"] == "login_switch"]
    assert len(switches) == (len(moves) if mode == "acting" else 0)
    assert len({a["id"] for a in history}) == len(history)
    assert all(f"{selected} → {target}" in notice
               for (selected, target), notice in zip(moves, notices))


@pytest.mark.parametrize("mode", ["dry_run", "acting"])
@pytest.mark.parametrize("changed", ["selection", "target"])
def test_login_move_can_return_after_a_no_switch_look(fixture, tmp_path, monkeypatch, mode, changed):
    pr, data = pool_login_fixture(fixture)
    pr["programs"] = []
    pr["windows"] = [w for w in pr["windows"] if w["pool"] == "claude"]
    state = new_state()
    state.update(mode=mode, acting_on=["*"] if mode == "acting" else [])
    calls, history, last = [], [], {}
    def invoke(args, text=""):
        calls.append(args)
        if args[0] == "steer":
            return manager_result()
        payload = copy.deepcopy(CLAUDE_OUTCOMES[0][0])
        payload["account"]["label"] = args[2]
        return command_result(payload)
    monkeypatch.setattr(loop, "_launch", invoke)
    spawn(monkeypatch, invoke)
    middle = ("personal", "personal") if changed == "selection" else ("third", "third")
    for index, (selected, target) in enumerate([("third", "personal"), middle,
                                               ("third", "personal"), ("third", "personal")]):
        pr["now"] += 60
        order = [target] + [label for label in ("third", "personal", "work") if label != target]
        for w in pr["windows"]:
            w["resets_at"] = pr["now"] + (order.index(w["account"].split(":")[1]) + 1) * 86400
        fresh = {"planned work": {"claude": target}}
        record = {"look": pr["now"], "actions": [], "allocation": planned_login_allocation(fresh, mode)}
        login_switch_call(record, tmp_path / f"{index}.json", pr,
                          {"claude_default_for_new_work": selected}, state,
                          history, last, fresh, set())
        flush_settled_notices(record, tmp_path / f"{index}.json", state, history)
        history += [a for a in record["actions"] if a.get("attempted")]
        last = record
    # The middle look clears the old recommendation; its return is a new update.
    assert sum(args[0] == "steer" for args in calls) == 3
    assert sum(args[0] == "claude_accounts" for args in calls) == (2 if mode == "acting" else 0)


CLAUDE_OUTCOMES = [
    ({"action": "default_only", "changed": True, "restarted": False,
      "account": {"label": "third", "email": "private@example.test"}}, 0, "switched"),
    ({"action": "default_only", "changed": False, "restarted": False,
      "account": {"label": "third"}}, 0, "already selected"),
    ({"action": "default_only", "error": "transition in progress; retry after it settles"}, 1, "refused"),
]


@pytest.mark.parametrize("payload,code,status", CLAUDE_OUTCOMES)
def test_login_claude_outcomes_do_not_pause(fixture, tmp_path, monkeypatch, payload, code, status):
    state, target = login_fixture(fixture, two=True)
    calls = []
    def invoke(args, text=""):
        calls.append((args, text))
        # The durable intent is the actuation row, committed before the child is spawned.
        from engine.store import Store
        with Store.open() as store:
            rows = store.read("SELECT * FROM alloc_actuations WHERE kind='login_switch' "
                              "ORDER BY rowid DESC LIMIT 1")
        assert rows and rows[0]["submission_state"] == "submitted"
        return manager_result() if args[0] == "steer" else command_result(payload, code=code)
    monkeypatch.setattr(loop, "_launch", invoke)
    spawn(monkeypatch, invoke)
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert [args[0] for args, _ in calls] == ["claude_accounts", "steer"]
    assert calls[0] == (["claude_accounts", "use", target, "--json"], "")
    assert calls[1][0] == ["steer", "--manager", "--allocator", "--writes", "--file", "-", "--record"]
    assert record["actions"][0]["outcome"]["status"] == status
    assert status in calls[1][1] and "personal → third" in calls[1][1]
    assert len(calls[1][1]) < 2000 and "\nNew:\n" in calls[1][1]
    assert "🎛️ ALLOCATOR" not in calls[1][1] and "[ap:" not in calls[1][1]
    assert "private@example.test" not in cockpit
    assert all(p["lines"] == 1 and p["state"] == "running" for p in saved["programs"].values())
    assert not any(key.startswith(("login:", "manager:")) for key in saved["programs"])
    assert any(line.startswith("New Claude work") for line in
               record["allocation"]["needs_you"]) is (status == "refused")
    if status == "refused":
        assert "bash scripts/oc.sh claude_accounts use third --json" in cockpit


@pytest.mark.parametrize("case", ["timeout", "two documents", "not JSON", "exception", "before reply"])
def test_login_claude_uncertain_never_retries(fixture, tmp_path, monkeypatch, case):
    state, _ = login_fixture(fixture)
    calls = []
    def invoke(args, text=""):
        calls.append((args, text))
        if args[0] == "steer":
            return manager_result()
        if case == "exception":
            raise OSError("lost account command reply")
        if case == "before reply":
            raise KeyboardInterrupt()
        return command_result(stdout='{} {}' if case == "two documents" else "not JSON",
                              timed_out=case == "timeout", code=None)
    monkeypatch.setattr(loop, "_launch", invoke)
    if case == "before reply":
        with pytest.raises(KeyboardInterrupt):
            run_fixture(fixture, tmp_path, state=state)
        # The journal, not a fabricated success, is the recovery authority.
        assert len(calls) == 1
        monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append((args, text)) or manager_result())
    else:
        record, state, cockpit = run_fixture(fixture, tmp_path, state=state)
        assert "outcome unknown" in cockpit
        assert record["actions"][0]["outcome"]["status"] == "uncertain"
    run_fixture(fixture, tmp_path, state=state)
    assert sum(args[0] == "claude_accounts" for args, _ in calls) == 1
    assert sum(args[0] == "steer" for args, _ in calls) == 1


@pytest.mark.parametrize("selected", [None, "third"])
def test_login_claude_unreadable_or_selected_decides_nothing(fixture, tmp_path, selected):
    state, _ = login_fixture(fixture)
    fixture["running"]["claude_default_for_new_work"] = selected
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert record["actions"] == []
    assert saved["programs"]["[ap:EXAMPL]"]["lines"] == 1
    assert saved["chatgpt_edge_anchor"] == fixture["now"]
    if selected is None:
        assert "selected login is unreadable" in cockpit


CHATGPT_OUTCOMES = [
    ({"ok": True, "phase": "confirmed", "attempted": True, "detail": "work ready: answered OK."}, 0, "switched"),
    ({"ok": True, "phase": "confirmed", "attempted": False, "detail": "work ready: answered OK."}, 0, "already selected"),
    ({"ok": False, "phase": "failed", "attempted": False, "detail": "not available; nothing was selected."}, 1, "refused"),
    ({"ok": False, "phase": "failed", "attempted": True, "restored": True,
      "detail": "work was not verified; switched back to personal, which answered OK."}, 1, "failed"),
    ({"ok": False, "phase": "changed", "detail": "another native caller selected a different login; that selection was left alone."}, 1, "failed"),
    ({"ok": False, "phase": "uncertain", "restored": False, "activeAtFinish": {},
      "detail": "switch-back was NOT verified; active login: unknown."}, 1, "uncertain"),
    ({"ok": False, "phase": "failed", "restored": False, "activeAtFinish": {"credential_id": "cred_private"},
      "detail": "switch-back was NOT verified; active login: personal."}, 1, "uncertain"),
    ({"ok": False, "detail": "work has no mapped opencode_credential_id"}, 1, "failed"),
    ({"ok": True, "phase": "confirmed", "attempted": True}, 1, "uncertain"),
    ({"ok": False, "phase": "failed", "attempted": False}, 0, "uncertain"),
]


@pytest.mark.parametrize("payload,code,status", CHATGPT_OUTCOMES)
def test_login_chatgpt_outcomes_do_not_pause(fixture, tmp_path, monkeypatch, payload, code, status):
    state, target = login_fixture(fixture, "chatgpt")
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append((args, text)) or
                        (manager_result() if args[0] == "steer" else command_result(payload, code=code)))
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert calls[0] == (["chatgpt_accounts", "use", target, "--json",
                         "--timeout", "10", "--probe-timeout", "60"], "")
    assert len(calls) == 2
    assert record["actions"][0]["outcome"]["status"] == status
    assert "a period edge" in calls[1][1]
    assert ("outcome unknown" if status == "uncertain" else status) in cockpit
    assert saved["programs"]["[ap:EXAMPL]"]["state"] == "running"
    assert saved["programs"]["[ap:EXAMPL]"]["lines"] == 1
    assert any(line.startswith("ChatGPT") for line in record["allocation"]["needs_you"]) is (
        status not in {"switched", "already selected"})


@pytest.mark.parametrize("mode,frozen", [("dry_run", False), ("acting", True)])
@pytest.mark.parametrize("pool", ["claude", "chatgpt"])
def test_login_dry_and_frozen_send_only_manager_once(fixture, tmp_path, monkeypatch, mode, frozen, pool):
    state, target = login_fixture(fixture, pool)
    state.update(mode=mode, frozen=frozen)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append((args, text)) or manager_result())
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1 and calls[0][0][0:2] == ["steer", "--manager"]
    assert all(a["kind"] in {"login_notice", "manager_notice"} for a in record["actions"])
    assert sum(a["attempted"] for a in record["actions"]) == 1
    assert "Would switch" in record["paragraph"] and "Would switch" in cockpit
    assert ("frozen" if frozen else "dry run") in calls[0][1]
    assert "first acting look" in calls[0][1]
    assert "the Manager is approved to carry it out on Dan's behalf" in calls[0][1]
    assert "login recommendation went to the Manager" in record["paragraph"]
    assert "nothing was sent or launched" not in record["paragraph"]
    assert saved["chatgpt_edge_anchor"] is None
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=saved)
    assert len(calls) == 1
    assert "nothing was sent or launched" in record["paragraph"]
    # Recommendation and switch are different decisions.
    saved.update(mode="acting", frozen=False)
    def act(args, text=""):
        calls.append((args, text))
        if args[0] == "steer":
            return manager_result()
        return command_result(CLAUDE_OUTCOMES[0][0] if pool == "claude" else CHATGPT_OUTCOMES[0][0])
    monkeypatch.setattr(loop, "_launch", act)
    run_fixture(fixture, tmp_path, state=saved)
    assert [a[0][0] for a in calls] == ["steer", f"{pool}_accounts", "steer"]


def test_login_refusal_is_not_resent_but_changed_selection_is_new(fixture, tmp_path, monkeypatch):
    state, _ = login_fixture(fixture)
    calls = []
    def invoke(args, text=""):
        calls.append((args, text))
        return manager_result() if args[0] == "steer" else command_result(CLAUDE_OUTCOMES[2][0], code=1)
    monkeypatch.setattr(loop, "_launch", invoke)
    _, state, _ = run_fixture(fixture, tmp_path, state=state)
    for _ in range(2):
        _, state, cockpit = run_fixture(fixture, tmp_path, state=state)
        assert "refused" in cockpit
    assert len(calls) == 2
    fixture["running"]["claude_default_for_new_work"] = "work"
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 4
    assert "work → third" in calls[-1][1]


def test_pool_selector_repeat_shows_current_comparison_without_retry(fixture, tmp_path, monkeypatch):
    state, target = login_fixture(fixture)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append(args) or
                        (manager_result() if args[0] == "steer" else command_result(CLAUDE_OUTCOMES[2][0], code=1)))
    _, state, _ = run_fixture(fixture, tmp_path, state=state)
    window = next(w for w in fixture["windows"] if w["account"] == "claude:third")
    window["resets_at"] += 86400
    fixture["now"] += 900
    record, _, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 2
    assert loop.login_reset(window["resets_at"]) in cockpit
    assert "Prior attempt at" in cockpit and "not run again" in cockpit
    assert loop.login_reset(window["resets_at"]) in record["paragraph"]


@pytest.mark.parametrize("at", ["after_login_switch", "before_state"])
@pytest.mark.parametrize("pool", ["claude", "chatgpt"])
def test_login_crash_recovers_notice_without_repeating_switch(fixture, tmp_path, monkeypatch, at, pool):
    state, target = login_fixture(fixture, pool)
    calls = []
    def invoke(args, text=""):
        calls.append((args, text))
        return manager_result() if args[0] == "steer" else command_result(
            CLAUDE_OUTCOMES[0][0] if pool == "claude" else CHATGPT_OUTCOMES[0][0])
    monkeypatch.setattr(loop, "_launch", invoke)
    spawn(monkeypatch, invoke)
    def crash(where):
        if where == at:
            raise RuntimeError("simulated crash")
    with pytest.raises(RuntimeError):
        run_fixture(fixture, tmp_path, state=state, crash=crash)
    assert loop.latest_record(tmp_path, loop._load_loop_state()) == {}
    fixture["running"]["claude_default_for_new_work" if pool == "claude" else "chatgpt_active"] = target
    fixture["now"] += 60
    _, saved, _ = run_fixture(fixture, tmp_path, state=state)
    if at == "after_login_switch":
        # The crashed switch is never resent; its ONE covering notice is a typed actuation.
        assert [args[0] for args, _ in calls] == [f"{pool}_accounts"]
        from engine.store import Store
        with Store.open() as store:
            notices = store.read("SELECT 1 FROM alloc_actuations WHERE kind='login_notice'")
        assert len(notices) == 1
    else:
        assert [args[0] for args, _ in calls] == [f"{pool}_accounts", "steer", "steer"]
        assert "Cleared:" in calls[-1][1]
    assert set(saved["programs"]) == {"[ap:EXAMPL]"}
    assert saved["chatgpt_edge_anchor"] == fixture["now"] - 60


def test_login_manager_unavailable_is_visible_and_never_resent(fixture, tmp_path, monkeypatch):
    state, _ = login_fixture(fixture)
    state["mode"] = "dry_run"
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append(args) or
                        command_result(stdout="REFUSED: no Manager is on duty; NOTHING SENT", code=1))
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1
    assert "no Manager is on duty" in cockpit
    assert "nothing was sent or launched" in record["paragraph"]
    _, _, cockpit = run_fixture(fixture, tmp_path, state=saved)
    assert len(calls) == 1
    assert "MODE · dry run" in cockpit   # the receipt is not replayed, and nothing is sent again


def test_login_public_details_keep_labels_not_private_identifiers():
    data = {"ok": False, "detail": "work: private@example.test C:\\private\\config.json "
            "/home/private/config.json cred_hidden saved-id",
            "fromCredentialId": "saved-id"}
    outcome = loop.login_outcome("chatgpt", command_result(data, code=1))
    assert "work" in outcome["detail"]
    for secret in ("private@example.test", "C:\\private", "/home/private", "cred_hidden", "saved-id"):
        assert secret not in outcome["detail"]
    assert loop.login_outcome("claude", command_result(stdout="[]"))["status"] == "uncertain"


@pytest.mark.parametrize("pool,payload", [
    ("claude", {"action": "default_only", "changed": True, "restarted": False, "account": []}),
    ("claude", {"action": "default_only", "changed": True, "restarted": False,
                "account": {"label": "personal"}}),
    ("chatgpt", {"ok": True, "phase": "confirmed", "attempted": True, "label": "personal"}),
    ("claude", {"action": "default_only", "phase": "uncertain", "changed": True,
                "restarted": False, "account": {"label": "third"}}),
])
def test_login_malformed_or_contradictory_success_is_uncertain(pool, payload):
    assert loop.login_outcome(pool, command_result(payload), target="third")["status"] == "uncertain"


@pytest.mark.parametrize("payload", [
    {"action": "default_only", "changed": True, "restarted": False, "account": "not an account object"},
    {"action": "default_only", "changed": True, "restarted": False, "account": {"label": "personal"}},
    {"action": "default_only", "changed": True, "restarted": False, "account": {"label": "third"},
     "phase": "uncertain"},
])
def test_login_claude_inconsistent_success_is_uncertain(payload):
    assert loop.login_outcome("claude", command_result(payload), target="third")["status"] == "uncertain"


def test_pool_selector_expiry_and_label_ties_are_shared_with_routes(fixture):
    state, _ = login_fixture(fixture)
    pr, _ = problem(fixture, state)
    windows = pr["windows"]
    assert loop.pool_login_targets(pr)[0] == {"claude": "third"}
    windows[0]["resets_at"] = windows[1]["resets_at"]
    assert loop.pool_login_targets(pr)[0] == {"claude": "personal"}


def test_login_retained_allocation_is_not_fresh_work(fixture, tmp_path):
    state, _ = login_fixture(fixture)
    state["programs"]["[ap:EXAMPL]"]["credit_hours"] = {
        w["id"]: -2 for w in fixture["windows"]}
    state["programs"]["[ap:EXAMPL]"]["logins"] = {"claude": "personal"}
    pr, _ = problem(fixture, state)
    previous = loop.greedy_fill(pr)
    previous["programs"][0]["logins"] = {"claude": "personal"}
    save_look(tmp_path, {"allocation": previous, "problem": pr, "look": pr["now"]})
    fixture["running"]["claude_default_for_new_work"] = "third"
    record, _, cockpit = run_fixture(fixture, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["logins"]["claude"] == "personal"
    assert record["fresh_logins"] == {}
    assert "New Claude work has no fresh period-0" in cockpit
    assert record["actions"] == []


def test_login_start_less_queue_entry_has_no_fresh_choice(fixture):
    state, target = login_fixture(fixture)
    p = fixture["programs"]["programs"][0]
    p["start"] = None
    state["programs"][p["key"]].update(state="queued", seats={})
    pr, _ = problem(fixture, state)
    fresh = {}
    row = loop.greedy_fill(pr, fresh_logins=fresh)["programs"][0]
    assert row["state"] == "waiting"
    assert "missing start arguments" in row["why"]
    assert fresh == {}


def test_login_summary_preserves_other_pool_advisory_fields(fixture):
    state, target = login_fixture(fixture)
    p = fixture["programs"]["programs"][0]
    p["ladders"]["helpers"] = {"roles": ["helper"], "seats": [{
        "agent": "ds41go-flash", "seat": "deepseek-v4.1-flash@max", "tier": "preferred", "q": 1,
        "routes": [{"agent": "ds41go-flash", "pool": "ledger"}]}]}
    fixture["windows"].append({**fixture["windows"][0], "id": "ledger:go/weekly",
                               "account": "ledger:go", "pool": "ledger"})
    fixture["prices"]["programs"][p["key"]]["prices"]["deepseek-v4.1-flash@max|helpers"] = {
        "ledger:go/weekly": {"mean": 0, "p90": 0, "label": "measured"}}
    pr, _ = problem(fixture, state)
    fresh = {}
    row = loop.greedy_fill(pr, fresh_logins=fresh)["programs"][0]
    assert row["logins"] == {"claude": target, "ledger": "go"}
    assert fresh[p["key"]] == {"claude": target}


def test_login_chatgpt_anchored_edges_resets_and_reanchor(fixture):
    state, _ = login_fixture(fixture, "chatgpt")
    pr, _ = problem(fixture, state)
    now = pr["now"]
    assert loop.chatgpt_period_edge(pr, state, {}) is True
    assert state["chatgpt_edge_anchor"] == now
    state["last_look_at"] = now
    pr["now"] = now + 6 * 3600 - 1
    assert loop.chatgpt_period_edge(pr, state, {}) is False
    state["last_look_at"] = pr["now"]
    pr["now"] += 1
    assert loop.chatgpt_period_edge(pr, state, {}) is True
    assert state["chatgpt_edge_anchor"] == now
    state["last_look_at"] = pr["now"]
    pr["now"] += 1
    assert loop.chatgpt_period_edge(pr, state, {}) is False
    old = {"problem": {"windows": [{**pr["windows"][0], "resets_at": pr["now"]}]}}
    assert loop.chatgpt_period_edge(pr, state, old) is True
    state["frozen"] = True
    assert loop.chatgpt_period_edge(pr, state, {}) is False
    assert state["chatgpt_edge_anchor"] is None
    state["frozen"] = False
    assert loop.chatgpt_period_edge(pr, state, {}) is True
    assert state["chatgpt_edge_anchor"] == pr["now"]
    # The language table, not a second six-hour constant, owns the interval.
    pr["language"]["defaults"]["period_grid_hours"][0] = 3
    state["last_look_at"] = pr["now"]
    pr["now"] += 3 * 3600
    assert loop.chatgpt_period_edge(pr, state, {}) is True


@pytest.mark.parametrize("trigger", ["first", "anchored", "reset", "hard", "between"])
def test_login_chatgpt_triggers_use_one_command(fixture, tmp_path, monkeypatch, trigger):
    state, target = login_fixture(fixture, "chatgpt")
    now = fixture["now"]
    if trigger != "first":
        state["chatgpt_edge_anchor"] = now - (6 * 3600 if trigger == "anchored" else 3600)
        state["last_look_at"] = now - 900
    if trigger == "reset":
        old = {**fixture["windows"][0], "resets_at": now - 300}
        save_look(tmp_path, {"problem": {"windows": [old]}, "look": now})
    if trigger == "hard":
        active = next(w for w in fixture["windows"] if w["account"] == "chatgpt:personal")
        active["used"] = 99
        fixture["prices"]["in_flight_p90"][active["id"]] = 2
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append((args, text)) or
                        (manager_result() if args[0] == "steer" else command_result(CHATGPT_OUTCOMES[0][0])))
    record, saved, cockpit = run_fixture(fixture, tmp_path, state=state)
    if trigger == "between":
        assert calls == []
        assert "waits for a period edge" in cockpit
    else:
        assert [a[0][0] for a in calls] == ["chatgpt_accounts", "steer"]
        assert ("personal reached its hard cap" if trigger == "hard" else "a period edge") in calls[1][1]
    assert saved["chatgpt_edge_anchor"] == (state.get("chatgpt_edge_anchor") or now)


def test_login_switch_precedes_queue_start(fixture, tmp_path, monkeypatch):
    state, target = login_fixture(fixture)
    fixture["running"]["sessions"] = []
    state["programs"]["[ap:EXAMPL]"].update(state="queued", seats={})
    calls = []
    def invoke(args, text=""):
        calls.append(args)
        if args[0] == "claude_accounts":
            return command_result(CLAUDE_OUTCOMES[0][0])
        if args[0] == "steer":
            return manager_result()
        return command_result(stdout="root [ap:EXAMPL]")
    monkeypatch.setattr(loop, "_launch", invoke)
    run_fixture(fixture, tmp_path, state=state)
    assert [args[0] for args in calls] == ["claude_accounts", "steer", "launch", "launch"]
    assert calls[2][-1] == "--dry-run" and "--dry-run" not in calls[3]


def test_login_freeze_reanchors_without_an_intermediate_look(fixture, tmp_path, capsys):
    state, target = login_fixture(fixture, "chatgpt")
    state["chatgpt_edge_anchor"] = fixture["now"] - 3600
    loop._persist_loop_state(state)
    assert loop.main(["freeze"]) == 0
    assert loop.main(["go"]) == 0
    state = loop._load_loop_state()
    assert state["chatgpt_edge_anchor"] is None
    assert "login recommendations" in capsys.readouterr().out
    pr, _ = problem(fixture, state)
    assert loop.chatgpt_period_edge(pr, state, {}) is True


def test_login_no_acting_programs_only_recommends(fixture, tmp_path, monkeypatch):
    state, target = login_fixture(fixture)
    state["acting_on"] = []
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append((args, text)) or manager_result())
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1 and "--manager" in calls[0][0]
    assert "dry run, nothing run" in calls[0][1]
    assert "Would switch" in record["paragraph"]


def test_login_freeze_after_crash_does_not_recover_old_anchor(fixture, tmp_path, monkeypatch):
    state, target = login_fixture(fixture, "chatgpt")
    loop._persist_loop_state(state)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text="": calls.append(args) or
                        (manager_result() if args[0] == "steer" else command_result(CHATGPT_OUTCOMES[0][0])))
    def crash(where):
        if where == "after_login_switch":
            raise RuntimeError("simulated crash")
    with pytest.raises(RuntimeError):
        run_fixture(fixture, tmp_path, state=state, crash=crash)
    monkeypatch.setattr(loop.time, "time", lambda: fixture["now"] + 30)
    assert loop.main(["freeze"]) == 0
    assert loop.main(["go"]) == 0
    state = loop._load_loop_state()
    fixture["now"] += 60
    fixture["running"]["chatgpt_active"] = target
    _, saved, _ = run_fixture(fixture, tmp_path, state=state)
    assert saved["chatgpt_edge_anchor"] == fixture["now"]
    assert [args[0] for args in calls] == ["chatgpt_accounts"]
    from engine.store import Store
    with Store.open() as store:   # the crashed switch's ONE covering notice is a typed actuation
        assert len(store.read("SELECT 1 FROM alloc_actuations WHERE kind='login_notice'")) == 1


def test_pool_fixture_three_claude_rooms_fill_in_expiry_order(fixture, monkeypatch):
    state, _ = login_fixture(fixture)
    template = fixture["windows"][0]
    # Dan's fleet reserve is 10 points a day, split 1 + 5 + 4 here.
    readings = [("third", 80, 1, 1), ("personal", 20, 5, 5), ("work", 0, 6, 4)]
    fixture["windows"] = [
        {**template, "id": f"claude:{label}/weekly", "account": f"claude:{label}",
         "used": used, "resets_at": fixture["now"] + days * 86400, "reserve_per_day": reserve,
         "in_flight_p90": .5, "committed_p90": .5}
        for label, used, days, reserve in readings]
    program = fixture["programs"]["programs"][0]
    program.update(hard=True, max_lines=400)
    seat = program["ladders"]["implementers"]["seats"][0]
    fixture["prices"]["programs"][program["key"]]["prices"] = {
        (seat["seat"], "implementers"): {
            w["id"]: {"mean": 1 / 192, "p90": 1 / 192, "label": "measured"}
            for w in fixture["windows"]}}
    state = seeded(fixture)
    state["programs"][program["key"]]["lines"] = 286
    pr, _ = problem(fixture, state)
    rooms, actual_room = [], loop.FillRoom
    def capture(problem):
        room = actual_room(problem)
        rooms.append(room)
        return room
    monkeypatch.setattr(loop, "FillRoom", capture)
    allocation = loop.greedy_fill(pr)
    room = rooms[0]
    line_cost = 1 / 32
    expected_lines = {"third": 112, "personal": 80, "work": 94}
    assert allocation["programs"][0]["lines"] == sum(expected_lines.values())
    assert allocation["programs"][0]["logins"]["claude"] == "third"
    for window in pr["windows"]:
        spend = room.used[window["id"]]
        label = window["account"].split(":")[1]
        assert spend == pytest.approx(expected_lines[label] * line_cost)
        assert 0 <= window["paced_room"][0] - spend < line_cost
        assert window["used"] + window["in_flight_p90"] + max(
            window["committed_p90"], spend) + loop.reserve(window, pr["now"]) <= window["limit"]
    total = sum(room.used.values())
    combined = sum(w["paced_room"][0] for w in pr["windows"])
    assert 0 <= combined - total < line_cost
    assert total > max(w["paced_room"][0] for w in pr["windows"])
    assert sum(w["reserve_per_day"] for w in pr["windows"]) == 10


def shared_pool_fixture(f, deepseek_first):
    p = f["programs"]["programs"][0]
    p.update({"class": "critical", "share": 1, "patience_hours": 12, "max_lines": 3})
    glm = {"agent": "glm53sub-max", "seat": "glm-5.3@max", "tier": "preferred", "q": 1,
           "routes": [{"agent": "glm53sub-max", "pool": "shared"}]}
    p["ladders"] = {"implementers": {"roles": ["implementer"], "seats": [glm]}}
    second = duplicate_program(f)
    ds = {"agent": "ds41go-flash", "seat": "deepseek-v4.1-flash@max",
          "tier": "preferred", "q": 1,
          "routes": [{"agent": "ds41go-flash", "pool": "shared"},
                     {"agent": "ds41go-flash", "pool": "deepseek_only"}]}
    second["ladders"]["implementers"]["seats"] = [ds]
    p["queue_place"], second["queue_place"] = (2, 1) if deepseek_first else (1, 2)
    template = copy.deepcopy(f["windows"][0])
    f["windows"] = [
        {**template, "id": "shared:main/weekly", "account": "shared:main", "pool": "shared",
         "used": 80, "resets_at": f["now"] + 86400,
         "pace": {"projected_percent_at_reset": {"h1": 50, "h6": 50}}},
        {**template, "id": "shared:main/monthly", "account": "shared:main", "pool": "shared",
         "kind": "monthly", "unit": "credits", "limit": 1000, "used": 0,
         "resets_at": f["now"] + 30 * 86400, "seconds": 30 * 86400,
         "pace": {"projected_percent_at_reset": {"h1": 50, "h6": 50}}},
        {**template, "id": "shared:main/5h", "account": "shared:main", "pool": "shared",
         "kind": "rolling_5h", "unit": "credits", "limit": 20, "used": 2,
         "resets_at": None, "seconds": 18000, "pace": {}},
        {**template, "id": "deepseek_only:main/weekly", "account": "deepseek_only:main",
         "pool": "deepseek_only", "used": 0, "resets_at": f["now"] + 2 * 86400,
         "pace": {"projected_percent_at_reset": {"h1": 50, "h6": 50}}}]
    for row, seat in ((p, glm), (second, ds)):
        f["prices"]["programs"][row["key"]].update(
            backlog_line_hours=None, prices={(seat["seat"], "implementers"): {
                w["id"]: {"mean": (2.5 if w["kind"] == "monthly" else 1.25) / 6,
                          "p90": (2.5 if w["kind"] == "monthly" else 1.25) / 6, "label": "measured"}
                for w in f["windows"] if w["pool"] == "shared" or row is second}})
    state = seeded(f)
    state["programs"] = {row["key"]: {"state": "queued", "lines": 3, "seats": {},
                                    "audit_level": "standard"} for row in (p, second)}
    return problem(f, state)[0]


@pytest.mark.parametrize("deepseek_first", [False, True])
def test_pool_fixture_shared_models_never_double_count(fixture, monkeypatch, deepseek_first):
    pr = shared_pool_fixture(fixture, deepseek_first)
    assert len({w["id"] for w in pr["windows"]}) == len(pr["windows"])
    rooms, actual_room = [], loop.FillRoom
    def capture(problem):
        room = actual_room(problem)
        rooms.append(room)
        return room
    monkeypatch.setattr(loop, "FillRoom", capture)
    loop.greedy_fill(pr)
    room = rooms[0]
    for w in pr["windows"]:
        if w["pool"] != "shared":
            continue
        summed = sum(mean for (key, wid), parts in room.own.items() if wid == w["id"]
                     for mean, high in parts)
        assert summed == pytest.approx(room.used.get(w["id"], 0))
        if loop.dated(w):
            assert summed <= w["paced_room"][0] + 1e-12
        assert w["used"] + summed + loop.reserve(w, pr["now"]) <= w["limit"]


@pytest.mark.parametrize("deepseek_first", [
    False, pytest.param(True, marks=pytest.mark.xfail(strict=True, reason=(
        "The greedy fallback takes expiring shared room for DeepSeek before GLM; "
        "the solver regression proves the global answer preserves both programs. "
        "Keep the fallback's existing expiry-first route ordering.")))])
def test_pool_fixture_shared_models_leave_glm_room(fixture, deepseek_first):
    pr = shared_pool_fixture(fixture, deepseek_first)
    rows = {r["key"]: r for r in loop.greedy_fill(pr)["programs"]}
    glm, ds = rows["[ap:EXAMPL]"], rows["[ap:SECOND]"]
    assert glm["lines"] == 3 and glm["state"] == "starting"
    assert ds["lines"] == 3 and ds["state"] == "starting"
    assert ds["logins"].get("deepseek_only") == "main"
    assert "shared" not in ds["logins"]
    assert glm["logins"] == {"shared": "main"}


def test_dwell_prevents_second_line_then_allows(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    saved = state["programs"]["[ap:EXAMPL]"]
    saved["last_steer_at"] = fixture["now"] - 45 * 60 + 1
    state.update(mode="acting", acting_on=["*"])

    def directives():
        from engine.store import Store
        with Store.open() as store:
            return len(store.read("SELECT 1 FROM alloc_directives"))

    run_fixture(fixture, tmp_path, state=state)
    assert directives() == 0
    saved["last_steer_at"] -= 1
    run_fixture(fixture, tmp_path, state=state)
    assert directives() == 1


def test_crash_never_resends_and_state_is_last(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])

    def directives():
        from engine.store import Store
        with Store.open() as store:
            return len(store.read("SELECT 1 FROM alloc_directives"))

    def crash(at):
        if at == "after_action":
            raise RuntimeError("simulated power loss")
    with pytest.raises(RuntimeError):
        run_fixture(fixture, tmp_path, state=state, crash=crash)
    assert loop.latest_record(tmp_path, loop._load_loop_state()) == {}
    assert directives() == 1
    fixture["now"] += 60
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    from engine.store import Store
    with Store.open() as store:
        rows = store.read("SELECT payload_sha256 FROM alloc_directives")
    # The recorded steer is recovered, never sent again; a changed decision is a new, distinct directive.
    assert len({row["payload_sha256"] for row in rows}) == len(rows)
    assert list((tmp_path / "looks").glob("*.json"))


def test_start_dry_run_first_refusal_and_never_resend(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    calls = []
    import oc_receipt
    receipt_line = oc_receipt.format_receipt(oc_receipt.build_receipt("ok", root="[ap:EXAMPL]"))
    def invoke(args, text=None):
        calls.append(args)
        return {"exit_code": 0, "stdout": receipt_line + "\n", "stderr": ""}
    monkeypatch.setattr(loop, "_launch", invoke)
    record, saved, _ = run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 2
    assert calls[0][-1] == "--dry-run"
    assert "--dry-run" not in calls[1]
    assert calls[1] == fixture["programs"]["programs"][0]["start"] + ["--json"]
    assert saved["programs"]["[ap:EXAMPL]"]["started_root"] == "[ap:EXAMPL]"
    def steers():
        from engine.store import Store
        with Store.open() as store:
            return (len(store.read("SELECT 1 FROM alloc_directives")),
                    len(store.read("SELECT 1 FROM msg_messages")))

    run_fixture(fixture, tmp_path, state=saved)
    assert len([args for args in calls if args[0] == "launch"]) == 2
    # A started launch with no observed session is a plan: nothing is steered for it yet.
    assert steers() == (0, 0)
    assert [args for args in calls if args[0] == "steer"] == []
    observing(fixture, "[ap:EXAMPL]")
    third, _, _ = run_fixture(fixture, tmp_path, state=saved)
    assert len(calls) == 2  # Never launches again and never shells out to subprocess steer.
    assert steers() == (1, 1)  # Its first run line commits atomically on the first look that sees it run.
    assert [a["kind"] for a in third["actions"] if a.get("attempted")] == ["steer"]


def test_dry_run_and_frozen_start_only_preview(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": "preview", "stderr": ""})
    record, _, _ = run_fixture(fixture, tmp_path)
    assert len(calls) == 1 and calls[0][-1] == "--dry-run"
    assert all(not a["attempted"] for a in record["actions"])
    calls.clear()
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"], frozen=True)
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 1 and calls[0][-1] == "--dry-run"


def test_start_refused_stays_queued(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 2, "stdout": "", "stderr": "missing authority"})
    record, saved, _ = run_fixture(fixture, tmp_path)
    assert len(calls) == 1 and calls[0][-1] == "--dry-run"
    assert "missing authority" in " ".join(record["allocation"]["needs_you"])
    assert saved["programs"]["[ap:EXAMPL]"]["state"] == "queued"


def test_flock_second_look_writes_nothing(tmp_path):
    with loop.LookLock(tmp_path):
        with pytest.raises(BlockingIOError):
            with loop.LookLock(tmp_path):
                pass
    assert sorted(p.name for p in tmp_path.iterdir()) == ["engine", "lock"]


def test_undo_pins_six_hours_and_modes_print_one_line(fixture, tmp_path, capsys, monkeypatch):
    state = seeded(fixture, running=True)
    p, _ = problem(fixture, state)
    p["programs"][0]["current"] = {"lines": 2, "seats": {}, "audit_level": "standard"}
    row = {**loop.row_template(p["programs"][0]),
           **loop.allocation_fields(state["programs"]["[ap:EXAMPL]"]), "state": "running"}
    seed_queue_rows(fixture)
    save_look(tmp_path, {"allocation": {"programs": [row]}, "problem": p, "look": fixture["now"]})
    loop._persist_loop_state(state)
    monkeypatch.setattr(loop.time, "time", lambda: fixture["now"])
    for args in (["act", "[ap:EXAMPL]"], ["freeze"], ["go"], ["undo", "[ap:EXAMPL]"]):
        assert loop.main(args) == 0
        assert len(capsys.readouterr().out.strip().splitlines()) == 1
    saved = loop._load_loop_state()["programs"]["[ap:EXAMPL]"]
    assert saved["pinned_until"] == fixture["now"] + 6 * 3600


def test_allocator_undo_sends_with_its_own_identity(fixture, tmp_path, monkeypatch):
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    saved = state["programs"]["[ap:EXAMPL]"]
    saved["role_seats"] = {}
    p, _ = problem(fixture, state)
    p["programs"][0]["current"] = {"lines": 2, "seats": {}, "role_seats": {}, "audit_level": "standard"}
    row = {**loop.row_template(p["programs"][0]), **loop.allocation_fields(saved), "state": "running"}
    seed_queue_rows(fixture)
    save_look(tmp_path, {"allocation": {"programs": [row]}, "problem": p, "look": fixture["now"]})
    loop._persist_loop_state(state)
    monkeypatch.setattr(loop.time, "time", lambda: fixture["now"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append((args, text)) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    assert loop.main(["undo", "[ap:EXAMPL]"]) == 0
    # The undo commits one directive; the retired subprocess steer never ran.
    assert calls == []
    # Dan's undo is a policy update too: the store follows the directive it committed.
    from engine.alloc import read_policy
    with Allocator.open() as writer:
        policy = read_policy(writer.store, "[ap:EXAMPL]")
    assert (policy["lines_cap"], policy["source"]) == (2, "dan")
    restored = loop._load_loop_state()["programs"]["[ap:EXAMPL]"]
    assert restored["pinned_until"] == fixture["now"] + 6 * 3600
    assert restored["pinned_directive_id"]


def test_timer_temporary_units_and_stubbed_systemctl(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "UNIT_DIR", tmp_path / "units")
    calls = []
    monkeypatch.setattr(loop.subprocess, "run", lambda args, **kw:
                        calls.append(args) or types.SimpleNamespace(returncode=0, stdout="timer status", stderr=""))
    assert loop.timer("install") == 0
    service = (loop.UNIT_DIR / "opencode-allocator.service").read_text()
    schedule = (loop.UNIT_DIR / "opencode-allocator.timer").read_text()
    assert "allocator run" in service
    assert "*:00,15,30,45:00" in schedule
    assert loop.timer("status") == 0
    assert loop.timer("remove") == 0
    assert not list(loop.UNIT_DIR.iterdir())
    assert calls and all(args[:2] == ["systemctl", "--user"] for args in calls)


def test_build_problem_one_adapter_and_flat_ninety_five(fixture):
    raw = copy.deepcopy(fixture["windows"])
    for w in raw:
        for new, old in (("limit", "size"), ("resets_at", "reset"), ("seconds", "width")):
            w[old] = w.pop(new)
    state = seeded(fixture)
    p = loop.build_problem(raw, fixture["programs"], fixture["prices"], state, fixture["now"])
    assert all("limit" in w and "size" not in w for w in p["windows"])
    w = p["windows"][1]
    assert loop.paced_room(w, w["resets_at"], fixture["now"], .95) == 950
    assert loop.paced_room(w, w["resets_at"] + w["seconds"], fixture["now"], .95) == 1900


def test_build_problem_preserves_declared_conversion(fixture):
    parent = fixture["windows"][0]
    child = {**parent, "id": parent["account"] + "/5h", "kind": "rolling_5h",
             "resets_at": None, "seconds": 18000,
             "conversion": {"parent": parent["id"], "ratio": 16.3,
                            "direction": "window_points_per_parent_point",
                            "basis": "estimate", "source": "Line A provider data"}}
    before = copy.deepcopy(child)
    pr = loop.build_problem([parent, child], fixture["programs"], {}, seeded(fixture), fixture["now"])
    adapted = next(w for w in pr["windows"] if w["id"] == child["id"])
    assert adapted["conversion"] == {
        "to": parent["id"], "ratio": 16.3, "direction": "window_points_per_parent_point",
        "basis": "estimate", "source": "Line A provider data"}
    assert child == before


@pytest.mark.parametrize("setting,enabled", [("on", True), ('"on"', True), ("off", False)])
def test_build_problem_wallets_from_shared_yaml_reader(fixture, setting, enabled):
    from oc_view import extract_yaml_block
    block = extract_yaml_block(
        f"```yaml\nseat_ladders: {{}}\npools:\n  wallets: {setting}\n```", "seat_ladders")
    fixture["programs"]["pools"] = block["pools"]
    wallet = {**fixture["windows"][0], "id": "kimi:main/balance:wallet",
              "account": "kimi:main", "pool": "kimi", "kind": "wallet", "unit": "usd",
              "resets_at": None, "seconds": None, "enabled": True}
    pr = loop.build_problem([wallet], fixture["programs"], {}, seeded(fixture), fixture["now"])
    assert bool(pr["windows"]) is enabled


@pytest.mark.parametrize("ratio", [16.3, 2.5])
def test_build_problem_fallback_multiplies_parent_points(fixture, ratio):
    parent = fixture["windows"][0]
    child = {**parent, "id": parent["account"] + "/5h", "kind": "rolling_5h",
             "resets_at": None, "seconds": 18000,
             "conversion": {"to": parent["id"], "ratio": ratio,
                            "direction": "window_points_per_parent_point", "basis": "estimate"}}
    seat = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"][0]["seat"]
    telemetry = {"rates": {"rows": [
        {"seat": seat, "role": "implementer", "pool": parent["account"], "unit": "points",
         "weighted_seat_hours": 2, "pool_units": {"pooled_mean": {"value": 3, "label": "measured"}}}
    ]}}
    pr = loop.build_problem([parent, child], fixture["programs"], telemetry, seeded(fixture), fixture["now"])
    cells = pr["programs"][0]["prices"][(seat, "implementers")]
    assert cells[parent["id"]]["mean"] == 3
    assert cells[child["id"]]["mean"] == pytest.approx(3 * ratio)
    assert cells[child["id"]]["p90"] == pytest.approx(3 * ratio)
    assert cells[child["id"]]["label"] == "prior"


@pytest.mark.parametrize("converted,direct", [(False, False), (False, True), (True, True)])
def test_build_problem_rolling_prices_need_conversion_or_native_rate(fixture, converted, direct):
    parent = fixture["windows"][0]
    child = {**parent, "id": parent["account"] + "/5h", "kind": "rolling_5h",
             "resets_at": None, "seconds": 18000}
    if converted:
        child["conversion"] = {"to": parent["id"], "ratio": 16.3,
                               "direction": "window_points_per_parent_point", "basis": "estimate"}
    seat = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"][0]["seat"]
    row = {"seat": seat, "role": "implementer", "pool": parent["account"], "unit": "points",
           "weighted_seat_hours": 2, "pool_units": {"pooled_mean": {"value": 3, "label": "measured"}}}
    rows = [row]
    if direct:
        rows.append({**row, "window": child["id"],
                     "pool_units": {"pooled_mean": {"value": 7, "label": "measured"}}})
    pr = loop.build_problem([parent, child], fixture["programs"], {"rates": {"rows": rows}},
                            seeded(fixture), fixture["now"])
    cells = pr["programs"][0]["prices"][(seat, "implementers")]
    assert cells[parent["id"]]["mean"] == 3
    cell = cells[child["id"]]
    assert cell["mean"] == (7 if direct else None)
    assert cell["p90"] == (7 if direct else None)
    assert cell["label"] == ("prior" if direct else "unmeasured")


def test_rolling_breakpoints_and_first_use():
    w = {"seconds": 18000, "used": 50, "observed_at": 0, "calls": [{"at": -100, "amount": 50}]}
    assert loop.rolling_peak(w, 60, 0, 21600) <= 100
    w["opens_at_first_use"] = True
    assert loop.rolling_peak(w, 60, 0, 21600) == 110


def test_same_inputs_same_bytes(fixture, tmp_path, monkeypatch):
    p, _ = problem(fixture)
    assert loop.canonical(loop.greedy_fill(p)) == loop.canonical(loop.greedy_fill(copy.deepcopy(p)))
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    one = run_fixture(fixture, a)[0]["allocation"]
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine-second"))
    two = run_fixture(copy.deepcopy(fixture), b)[0]["allocation"]
    assert loop.canonical(one) == loop.canonical(two)


def test_role_seats_keep_role_exceptions_out_of_ladder_namespace(fixture):
    free_preferred(fixture)
    program = fixture["programs"]["programs"][0]
    block = copy.deepcopy(program["ladders"]["implementers"])
    block.update(roles=["quick worker"], ladder="implementers")
    block["seats"] = [block["seats"][1]]
    block["seats"][0].update(q=1, tier="preferred")
    program["role_overrides"] = {"quick worker": block}
    pr, _ = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert set(row["seats"]) == {"implementers"}
    assert row["role_seats"]["quick worker"][0]["agent"] == "glm53sub-max"
    row["state"] = "running"
    change = loop.change_for(row, pr["programs"][0], fixture["now"])
    assert "quick worker" in change["seats"]
    assert "implementer" in change["seats"]
    assert "implementer, quick worker" not in change["seats"]


@pytest.fixture
def occupancy_fixture(fixture):
    """A free Kimi support choice beside one real ChatGPT implementer."""
    f = free_preferred(fixture)
    p = f["programs"]["programs"][0]
    p.update(max_lines=1, hard=True)
    p["ladders"]["implementers"]["seats"] = p["ladders"]["implementers"]["seats"][:1]
    kimi = {"agent": "kimi31-max", "seat": "kimi-k3.1-pro@max", "tier": "preferred",
            "rating": 1, "q": 1, "routes": [{"agent": "kimi31-max", "pool": "kimi"}]}
    p["ladders"]["support"] = {"roles": ["test analyst", "navigator"], "strict": False,
                                "exposure": .25, "seats": [kimi]}
    w = {**f["windows"][1], "id": "kimi:main/monthly", "account": "kimi:main",
         "pool": "kimi", "kind": "monthly", "seconds": 30 * 86400, "limit": 1000}
    f["windows"].append(w)
    prices = f["prices"]["programs"][p["key"]]
    prices["prices"][(kimi["seat"], "support")] = {
        w["id"]: {"mean": 1, "p90": 1, "label": "measured"}}
    return f


@pytest.mark.parametrize("factor,overhead", [(0, 0), (.2, 0), (0, .2)])
def test_zero_hour_support_choice_uses_no_cap_slot(occupancy_fixture, factor, overhead):
    f = occupancy_fixture
    key = f["programs"]["programs"][0]["key"]
    f["prices"]["programs"][key]["options"][0]["eta"]["support"] = factor
    f["prices"]["programs"][key]["overhead_seat_hours_per_hour"] = {"support": overhead}
    f["prices"]["occupied_seats"] = {"kimi": 4}
    pr, _ = problem(f)
    row = loop.greedy_fill(pr)["programs"][0]
    assert pr["seat_caps"]["kimi"] == 0
    assert row["state"] == ("starting" if factor + overhead == 0 else "waiting")
    if factor + overhead == 0:
        assert row["seats"]["support"]["agent"] == "kimi31-max"
        room = loop.FillRoom(pr)
        loop.reserve_current(room, pr["programs"][0], row)
        assert room.counts.get("kimi", 0) == 0
        assert "kimi:main/monthly" not in loop.cost_profile(pr["programs"][0], row, pr["windows"])


@pytest.mark.parametrize("role_local", [False, True])
@pytest.mark.parametrize("factor,overhead,expected", [(0, 0, 0), (.2, 0, 1), (0, .2, 1)])
def test_standing_support_slots_follow_work(occupancy_fixture, role_local, factor, overhead, expected):
    f = occupancy_fixture
    p = f["programs"]["programs"][0]
    f["prices"]["programs"][p["key"]]["options"][0]["eta"]["support"] = factor
    f["prices"]["programs"][p["key"]]["overhead_seat_hours_per_hour"] = {"support": overhead}
    state = seeded(f, running=True)
    saved = state["programs"][p["key"]]
    chosen = {"agent": "kimi31-max", "seat": "kimi-k3.1-pro@max"}
    if role_local:
        p["role_overrides"] = {"navigator": {**copy.deepcopy(p["ladders"]["support"]),
                                            "roles": ["navigator"], "ladder": "support"}}
        saved["role_seats"] = {"navigator": [chosen]}
    else:
        saved["seats"]["support"] = chosen
    pr, _ = problem(f, state)
    room = loop.FillRoom(pr)
    assert room.counts.get("kimi", 0) == expected
    loop.reserve_current(room, pr["programs"][0], pr["programs"][0]["current"])
    assert room.counts.get("kimi", 0) == expected


def test_four_working_role_seats_refuse_fifth_kimi_start(occupancy_fixture):
    f = occupancy_fixture
    template = f["programs"]["programs"][0]
    template["role_overrides"] = {"navigator": {
        **copy.deepcopy(template["ladders"]["support"]), "roles": ["navigator"], "ladder": "support"}}
    # The ladder choice is dormant because every role has its own override.
    template["ladders"]["support"]["roles"] = ["navigator"]
    f["prices"]["programs"][template["key"]]["options"][0]["eta"]["support"] = .2
    state = seeded(f, running=True)
    for index in range(1, 5):
        p = template if index == 1 else duplicate_program(f, key=f"[ap:ROLE{index}]", place=index)
        current = copy.deepcopy(state["programs"][template["key"]])
        current["seats"] = {"implementers": [
            {"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]}
        current["role_seats"] = {"navigator": [{"agent": "kimi31-max", "seat": "kimi-k3.1-pro@max"}]}
        state["programs"][p["key"]] = current
    queued = duplicate_program(f, key="[ap:FIFTH1]", place=5)
    kimi = copy.deepcopy(template["ladders"]["support"]["seats"][0])
    queued.update(ladders={"implementers": {"roles": ["implementer"], "strict": False, "seats": [kimi]}},
                  role_overrides={})
    pr, _ = problem(f, state)
    room = loop.FillRoom(pr)
    assert room.counts["kimi"] == 4
    fifth = pr["programs"][-1]
    assert loop.fill_program(pr, fifth, room)["state"] == "waiting"
    assert loop.greedy_fill(pr)["programs"][-1]["state"] == "waiting"


@pytest.mark.parametrize("strict", [False, True])
def test_withdrawn_role_exception_restores_parent_at_next_boundary(occupancy_fixture, tmp_path, strict):
    f = occupancy_fixture
    p = f["programs"]["programs"][0]
    support = p["ladders"]["support"]
    replacement = copy.deepcopy(p["ladders"]["implementers"]["seats"][0])
    support.update(seats=[replacement], strict=strict)
    prices = f["prices"]["programs"][p["key"]]
    prices["options"][0]["eta"]["support"] = .2
    prices["prices"][(replacement["seat"], "support")] = copy.deepcopy(
        prices["prices"][(replacement["seat"], "implementers")])
    state = seeded(f, running=True)
    saved = state["programs"][p["key"]]
    saved.update(since=f["now"] - 1, last_steer_at=f["now"] - 1,
                 seats={"implementers": [{"agent": replacement["agent"], "seat": replacement["seat"], "lines": 1}],
                        "support": {"agent": replacement["agent"], "seat": replacement["seat"]}},
                 role_seats={"navigator": [{"agent": "kimi31-max", "seat": "kimi-k3.1-pro@max"}]})
    pr, _ = problem(f, copy.deepcopy(state))
    assert loop.forbidden_assignments(pr["programs"][0], pr["programs"][0]["current"]) == {("role", "navigator")}
    record, _, _ = run_fixture(f, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    assert row["lines"] == 1 and row["state"] == "running"
    assert not row["role_seats"]
    steers = [a for a in record["actions"] if a["kind"] == "steer"]
    assert len(steers) == 1  # Recent stand, zero gain and the dwell cannot retain a withdrawn seat.
    # The action's typed after-fields carry the replacement seat; its prose is display only.
    assert any(json.dumps(rows) and replacement["agent"] in json.dumps(rows)
               for rows in (steers[0]["after"].get("role_seats") or {}).values()) or \
        replacement["agent"] in json.dumps(steers[0]["after"])
    assert steers[0]["after"]["role_seats"] == {}


@pytest.mark.parametrize("reset,days", [("2026-12-01", 30), ("2027-02-01", 31),
                                        ("2027-03-01", 28), ("2028-03-01", 29)])
def test_kimi_month_width_enables_measured_turn_relay(occupancy_fixture, reset, days):
    f = occupancy_fixture
    w = f["windows"][-1]
    w.update(seconds=None, period="monthly", resets_at=loop.epoch(reset + "T00:00:00Z"))
    f["now"] = w["resets_at"] - 10 * 86400
    width = days * 86400
    elapsed = width - 10 * 86400
    hourly = .95 * w["limit"] / (days * 24)
    w["used"] = .95 * w["limit"] * elapsed / width + 4 * hourly
    state = seeded(f, running=True)
    p = f["programs"]["programs"][0]
    p["ladders"] = {"implementers": {**p["ladders"]["implementers"],
                                      "seats": p["ladders"]["support"]["seats"]}}
    second = duplicate_program(f)
    state["programs"][second["key"]] = copy.deepcopy(state["programs"][p["key"]])
    state["programs"][second["key"]]["running_accounts"] = ["kimi:main"]
    state["programs"][p["key"]]["running_accounts"] = ["kimi:main"]
    state["pools"]["kimi:main"]["ahead_hours_last"] = 3.5
    pr, _ = problem(f, state)
    month = next(item for item in pr["windows"] if item["id"] == w["id"])
    assert month["seconds"] == width
    assert loop.window_ahead(month, f["now"], .95) == pytest.approx(4)
    closure = pr["programs"][1]["rule"]["closed_routes"]["kimi:main"]
    assert closure["reason"] == "turn"
    assert closure["until"] == pytest.approx(f["now"] + 4 * 3600)
    assert not pr["programs"][1]["rule"].get("pause")
    assert not pr["programs"][0]["rule"].get("pause")
    # The relay is measured and worsening, never a forecast or a flat overrun.
    for basis, previous in [("stale", 3.5), ("measured", 4.01)]:
        control = copy.deepcopy(f)
        control["windows"][-1]["basis"] = basis
        old = copy.deepcopy(state)
        old["pools"]["kimi:main"]["ahead_hours_last"] = previous
        checked, _ = problem(control, old)
        assert not any(p["rule"].get("pause") == "turn" for p in checked["programs"])


def test_missing_period_width_uses_observed_previous_reset(occupancy_fixture):
    f = occupancy_fixture
    w = f["windows"][-1]
    w.update(seconds=None, kind="period", period="period", resets_at=f["now"] + 10 * 86400)
    state = seeded(f, running=True)
    previous = w["resets_at"] - 31 * 86400
    state["programs"]["[ap:EXAMPL]"]["credit_resets"] = {w["id"]: previous}
    pr, _ = problem(f, state)
    assert next(item for item in pr["windows"] if item["id"] == w["id"])["seconds"] == 31 * 86400
    # A future reset is not evidence of a previous boundary.
    state["programs"]["[ap:EXAMPL]"]["credit_resets"][w["id"]] = w["resets_at"]
    pr, _ = problem(f, state)
    assert next(item for item in pr["windows"] if item["id"] == w["id"])["seconds"] is None


@pytest.mark.parametrize("priced", [False, True])
@pytest.mark.parametrize("started", [False, True])
def test_rootless_queue_never_absorbs_unattributed_spend(fixture, priced, started):
    f = fixture
    p = f["programs"]["programs"][0]
    p["program"] = None
    state = seeded(f)
    if started:
        state["programs"][p["key"]]["started_root"] = "[ap:STRT01]"
    w = f["windows"][0]
    original = copy.deepcopy(f["windows"])
    calls = [{"program": program, "pool": w["account"], "unit": w["unit"],
              "timestamp": f["now"] - 1, "cost": cost}
             for program, cost in [(None, 17), ("[ap:STRT01]", 3), ("[ap:OTHER1]", 5)]]
    if priced:
        f["prices"]["priced_cells"] = calls
    else:
        f["prices"]["costs"] = {"rows": [
            {**call, "pool_units": {"value": call["cost"], "label": "measured"}} for call in calls]}
    pr = loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])
    expected = {w["id"]: 3} if started else {}
    assert pr["programs"][0]["measured_spend"] == expected
    assert pr["programs"][0]["cap_debits"] == expected
    assert f["windows"] == original
    assert next(window for window in pr["windows"] if window["id"] == w["id"])["used"] == w["used"]


def test_family_rule_and_seat_caps(fixture):
    free_preferred(fixture)
    program = fixture["programs"]["programs"][0]
    impl = program["ladders"]["implementers"]["seats"][0]
    program["ladders"]["deciding"] = {
        "roles": ["adjudicator"], "strict": False, "exposure": 1,
        "seats": [copy.deepcopy(impl)]}
    program["rules"] = {"deciding_ladders": ["deciding"]}
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"][
        (impl["seat"], "deciding")] = copy.deepcopy(
            fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"][(impl["seat"], "implementers")])
    fixture["programs"]["programs"][0]["class"] = "critical"
    fixture["programs"]["programs"][0]["patience_hours"] = 12
    pr, _ = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["seats"]["implementers"][0]["seat"] != row["seats"]["deciding"]["seat"]
    fixture["programs"]["seat_caps"]["zai"] = 0
    pr, _ = problem(fixture)
    assert loop.greedy_fill(pr)["programs"][0]["state"] == "waiting"


def test_window_watch_really_blocks_an_increase(fixture):
    free_preferred(fixture)
    w = copy.deepcopy(fixture["windows"][0])
    w.update(id="chatgpt:personal/five", kind="rolling_5h", resets_at=None, seconds=18000, used=90)
    fixture["windows"].append(w)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPL]"].update(credit_hours={wid: 4}, credit_rates={wid: 1})
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["rule"]["lines"] == 1
    assert not pr["programs"][0]["rule"].get("pause")
    assert loop.greedy_fill(pr)["programs"][0]["lines"] == 1


def test_hard_cap_closes_login_not_every_program(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    state = seeded(fixture, running=True)
    state["programs"]["[ap:SECOND]"] = copy.deepcopy(state["programs"]["[ap:EXAMPL]"])
    w = fixture["windows"][0]
    for saved in state["programs"].values():
        saved["running_accounts"] = [w["account"]]
    w["used"] = 99
    w["committed_p90"] = 2
    fixture["prices"]["programs"]["[ap:SECOND]"]["committed_p90"] = {w["id"]: 2}
    pr, _ = problem(fixture, state)
    assert pr["programs"][1]["rule"]["closed_routes"][w["account"]]["reason"] == "hard_cap"
    assert all(not p["rule"].get("pause") for p in pr["programs"])


def test_strict_never_sends_seat_or_audit_fields(fixture):
    free_preferred(fixture)
    program = fixture["programs"]["programs"][0]
    program["care"] = "strict"
    program["ladders"]["implementers"]["strict"] = True
    pr, _ = problem(fixture, seeded(fixture, running=True))
    row = loop.greedy_fill(pr)["programs"][0]
    row["audit_level"] = "thorough"
    change = loop.change_for(row, pr["programs"][0], fixture["now"])
    assert "seats" not in change and "audit_level" not in change


def test_no_price_or_solver_never_pauses_running_work(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"] = {}
    pr, _ = problem(fixture, state)
    allocation = loop.decide(pr, {"programs": [{
        "key": "[ap:EXAMPL]", "state": "running", "lines": 1,
        "seats": {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]},
        "audit_level": "standard"}]})
    assert allocation["decider"] == "last"
    assert allocation["programs"][0]["state"] == "running"
    assert allocation["programs"][0]["lines"] > 0


def test_statements_are_read_live_never_from_a_sidecar(tmp_path, monkeypatch):
    data = {"schema": "allocator-statements/1", "read_at": 10}
    monkeypatch.setattr(loop, "_launch", lambda *args: data)
    assert loop.read_statements(tmp_path) == data
    monkeypatch.setattr(loop, "_launch", lambda *args: (_ for _ in ()).throw(ValueError("reader down")))
    with pytest.raises(ValueError, match="reader failed"):
        loop.read_statements(tmp_path)


def test_stale_statements_show_age_and_need_you_not_pause(fixture, tmp_path):
    free_preferred(fixture)
    fixture["programs"]["statements_read_at"] = fixture["now"] - 3601
    state = seeded(fixture, running=True)
    fixture["programs"]["programs"][0]["hard"] = True
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert "statements are" in " ".join(record["allocation"]["needs_you"])
    assert record["allocation"]["programs"][0]["state"] == "running"


def test_line_count_mapping_counts_fanout_not_support(fixture):
    state = new_state()
    fixture["running"]["sessions"] = [
        {"program": "[ap:EXAMPL]", "sid": "one", "seat_role": "implementer"},
        {"program": "[ap:EXAMPL]", "sid": "two", "seat_role": "implementer"},
        {"program": "[ap:EXAMPL]", "sid": "three", "seat_role": "adjudicator"}]
    loop.observe(fixture["programs"], fixture["running"], state)
    assert state["programs"]["[ap:EXAMPL]"]["observed_lines"] == 2
    loop.observe(fixture["programs"], fixture["running"], state, {"[ap:EXAMPL]": {"lines": 7}})
    assert state["programs"]["[ap:EXAMPL]"]["observed_lines"] == 7


def test_nonqueue_running_program_is_never_steered(fixture, tmp_path, monkeypatch):
    fixture["running"]["sessions"] = [{"program": "[ap:OUTSID]", "sid": "outside", "seat_role": "implementer"}]
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None:
                        calls.append(args) or {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert any(p["state"] == "not_on_queue" for p in record["allocation"]["programs"])
    assert not any("[ap:OUTSID]" in args for args in calls)


def test_mode_commands_commit_no_directive(fixture, tmp_path):
    loop._persist_loop_state(seeded(fixture))

    def directives():
        from engine.store import Store
        with Store.open() as store:
            return len(store.read("SELECT 1 FROM alloc_directives"))

    before = directives()
    for args in (["act", "--all"], ["freeze"], ["go"]):
        assert loop.main(args) == 0
    assert directives() == before


def test_run_exit_codes_with_fixture_and_busy_lock(fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "read_live", lambda *args: (
        fixture["windows"], fixture["programs"], fixture["prices"], fixture["running"], {}, fixture["now"]))
    assert loop.main_run([]) == 0

    def counts():
        from engine.store import Store
        with Store.open() as store:
            return (len(store.read("SELECT 1 FROM alloc_artifacts")),
                    len(store.read("SELECT 1 FROM alloc_directives")),
                    len(store.read("SELECT 1 FROM alloc_actuations")),
                    len(store.read("SELECT 1 FROM alloc_look_state")))

    with loop.LookLock(tmp_path):
        before = counts()
        assert loop.main_run([]) == 3
        assert counts() == before
    monkeypatch.setattr(loop, "read_live", lambda *args: (
        [], fixture["programs"], fixture["prices"], fixture["running"], {}, fixture["now"]))
    assert loop.main_run([]) == 2


def test_verb_table_help_and_missing_handlers(capsys, monkeypatch, tmp_path):
    actual = importlib.import_module
    def missing_plan(name):
        if name == "oc_allocator_plan":
            raise ModuleNotFoundError("test module absent", name=name)
        return actual(name)
    monkeypatch.setattr(importlib, "import_module", missing_plan)
    with pytest.raises(SystemExit) as exit_info:
        oc_allocator.main(["--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    for verb in ("pools", "check", "solve", "run", "programs", "price", "setup", "act", "freeze",
                 "go", "undo", "timer", "status", "why", "what-if", "pin", "never", "hold", "set", "replay"):
        assert verb in help_text
    assert oc_allocator.main(["setup"]) == 2
    assert "setup: not built yet (G3)" in capsys.readouterr().out
    assert oc_allocator.main(["setup", "--help"]) == 0
    for verb in ("run", "act", "freeze", "go", "undo", "timer"):
        with pytest.raises(SystemExit) as exit_info:
            oc_allocator.main([verb, "--help"])
        assert exit_info.value.code == 0
    file = tmp_path / "problem.json"
    loop.atomic_json(file, {"schema": "seat-allocation-problem/2"})
    assert oc_allocator.main(["solve", "--file", str(file)]) == 2
    assert oc_allocator.main(["solve", "--file=" + str(file)]) == 2
    assert "solve: not built yet (G3)" in capsys.readouterr().out


def test_lazy_dispatch_handler_calling_convention(monkeypatch):
    actual = importlib.import_module
    seen = []
    modules = {
        "oc_allocator_compile": types.SimpleNamespace(main=lambda args: seen.append(args) or 7),
        "oc_allocator_cockpit": types.SimpleNamespace(main=lambda args: seen.append(args) or 8),
    }
    monkeypatch.setattr(importlib, "import_module", lambda name: modules[name] if name in modules else actual(name))
    assert oc_allocator.main(["programs", "--json"]) == 7
    assert seen.pop() == ["--json"]
    assert oc_allocator.main(["set", "[ap:EXAMPL]", "care", "open"]) == 8
    assert seen.pop() == ["set", "[ap:EXAMPL]", "care", "open"]


def test_throttle_still_reduces_lines_in_debt(fixture):
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPL]"].update(
        lines=2, credit_hours={wid: -4}, credit_rates={wid: 1}, credit_at_last_change={wid: 0},
        seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]})
    fixture["windows"][0].update(basis="measured", used=0)
    fixture["windows"][0]["pace"] = {}  # No Extras can reverse the throttle.
    fixture["windows"][1]["pace"] = {}
    pr, _ = problem(fixture, state)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == "running" and row["lines"] == 1
    assert "line-scaling credit fell" in row["why"]


def test_existing_cast_reserves_room_for_later_programs(fixture):
    free_preferred(fixture)
    duplicate_program(fixture)
    fixture["programs"]["programs"][0]["hard"] = True
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPL]"].update(
        lines=1, credit_hours={fixture["windows"][0]["id"]: -1},
        seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]})
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"][("gpt-6.1-sol@xhigh", "implementers")][
        fixture["windows"][0]["id"]].update(mean=20, p90=20)
    pr, _ = problem(fixture, state)
    room = loop.FillRoom(pr)
    row = loop.fill_program(pr, pr["programs"][0], room)
    assert row["state"] == "running"
    assert room.own[("[ap:EXAMPL]", fixture["windows"][0]["id"])]


def test_extras_credit_is_granted_for_actual_elapsed_hours(fixture):
    free_preferred(fixture)
    state = seeded(fixture, running=True)
    wid = fixture["windows"][0]["id"]
    state["programs"]["[ap:EXAMPL]"]["extras_rates"] = {wid: 3}
    pr, _ = problem(fixture, state)
    pace = loop.line_rate(pr["windows"][0], fixture["now"], .95) / 3
    loop.update_credits(pr, state, {}, since=fixture["now"] - 900)
    assert state["programs"]["[ap:EXAMPL]"]["credit_units"][wid] == pytest.approx((pace + 3) / 4)


def test_spend_join_uses_already_priced_native_call_cells(fixture):
    fixture["prices"].pop("spend")
    fixture["prices"]["priced_cells"] = [
        {"program": "[ap:EXAMPL]", "pool": "chatgpt:personal", "unit": "points", "cost": 2},
        {"program": "[ap:EXAMPL]", "pool": "chatgpt:personal", "unit": "points", "cost": 3},
        {"program": "[ap:EXAMPL]", "pool": "zai:main", "unit": "credits", "cost": 100},
        {"program": "[ap:OTHER1]", "pool": "chatgpt:personal", "unit": "points", "cost": 50},
    ]
    pr, _ = problem(fixture)
    amounts = pr["programs"][0]["measured_spend"]
    assert amounts == {"chatgpt:personal/weekly": 5, "zai:main/weekly": 100}


def test_long_window_fit_used_for_short_interval_cells(monkeypatch, fixture):
    calls = []
    class DB:
        row_factory = None
        def execute(self, sql):
            assert sql == "BEGIN"
        def close(self):
            pass
    import sqlite3
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kw: DB())
    telemetry = types.SimpleNamespace(
        DEFAULT_DB=Path("/unused"),
        prepare_snapshot=lambda db, start, end, **kwargs: calls.append(
            ("prepared", start, end, kwargs)) or {"long": {}, "reserve": {}, "priced_cells": []},
        seat_rates=lambda *args, **kwargs: {"rows": []},
        seat_speed=lambda *args, **kwargs: {"pairs": []},
        program_multipliers=lambda *args, **kwargs: {"rows": []},
        daily_reserve=lambda *args, **kwargs: {"rows": []},
    )
    actual = importlib.import_module
    monkeypatch.setattr(importlib, "import_module", lambda name:
                        telemetry if name == "allocator_telemetry" else actual(name))
    result = loop.read_telemetry(fixture["programs"], fixture["now"] - 900, fixture["now"])
    assert calls == [("prepared", fixture["now"] - 14 * 86400, fixture["now"],
                      {"cells_since": fixture["now"] - 900, "reserve_since": fixture["now"] - 7 * 86400})]
    assert result["priced_cells"] == []


def test_saved_context_and_registered_problem_are_the_exact_inputs(fixture, tmp_path):
    record, state, _ = run_fixture(fixture, tmp_path)
    from engine.room import Room
    room = Room.open()
    try:
        items = room.allocator_artifacts(look_id=record["look_id"],
                                         artifact_kind="problem_input")["data"]["items"]
    finally:
        room.store.close()
    assert items
    assert loop.read_json(Path(items[0]["path"])) == loop._jsonable(record["problem"])
    assert record["context"]["now"] == fixture["now"]
    assert record["context"]["windows"] == record["problem"]["windows"]


def test_prepaid_balance_display_does_not_trip_cash_window_watch(fixture):
    fixture["windows"].append({
        "id": "openrouter:main/balance:prepaid", "account": "openrouter:main", "pool": "openrouter",
        "source_id": "balance:prepaid", "kind": "cash", "unit": "usd", "limit": 1000, "used": 990,
        "resets_at": None, "seconds": None, "basis": "measured"})
    pr, _ = problem(fixture)
    assert not any(w["id"].endswith("balance:prepaid") for w in pr["windows"])


def test_start_advance_is_visible_without_forecast_debit(fixture):
    free_preferred(fixture)
    pr, state = problem(fixture)
    row = loop.greedy_fill(pr)["programs"][0]
    assert row["state"] == "starting"
    assert row["pace_hours"] < 0
    assert "advance" in row["why"]
    assert state["programs"]["[ap:EXAMPL]"].get("credit_units", {}) == {}


def test_g4_gets_exact_snapshots_and_one_paragraph(fixture, tmp_path, monkeypatch):
    snapshot = {"schema": "allocator-statements/1", "read_at": fixture["now"],
                "ladders": {}, "queue": {"entries": []}, "programs": {}}
    fixture["prices"]["statements"] = snapshot
    actual = importlib.import_module
    seen = []
    def render(allocation, state, programs):
        seen.append(copy.deepcopy(allocation))
        return "G4 cockpit\n" + allocation["dry_run_paragraph"] + "\n"
    monkeypatch.setattr(importlib, "import_module", lambda name: types.SimpleNamespace(render=render)
                        if name == "oc_allocator_cockpit" else actual(name))
    record, _, cockpit = run_fixture(fixture, tmp_path)
    assert record["statements"] == snapshot
    assert record["programs"] == fixture["programs"]
    assert seen[0]["dry_run_paragraph"] == record["paragraph"]
    assert cockpit.count(record["paragraph"]) == 1


def test_turn_wait_retains_its_closed_login_until_back_on_line(fixture):
    free_preferred(fixture)
    w = fixture["windows"][0]
    total_hours = w["seconds"] / 3600
    elapsed = total_hours - (w["resets_at"] - fixture["now"]) / 3600
    w["used"] = .95 * w["limit"] * (elapsed + 2) / total_hours
    state = seeded(fixture)
    state["programs"]["[ap:EXAMPL]"].update(
        state="paused", lines=0,
        wait={"reason": "turn", "until": fixture["now"] + 7200, "account": w["account"]})
    state["pools"][w["account"]]["ahead_hours_last"] = 3
    pr, _ = problem(fixture, state)
    assert w["account"] in pr["programs"][0]["rule"]["hard"]
    assert not pr["programs"][0]["rule"].get("pause")
    w["used"] = .95 * w["limit"] * elapsed / total_hours
    pr, _ = problem(fixture, state)
    assert not pr["programs"][0]["rule"].get("pause")
    assert w["account"] not in pr["programs"][0]["rule"]["hard"]


def test_standing_seat_cap_includes_outside_queue(fixture):
    fixture["prices"]["occupied_seats"] = {"kimi": 4}
    pr, _ = problem(fixture)
    assert pr["seat_caps"]["kimi"] == 0


def test_stateful_rootless_entry_is_not_started_twice_after_reorder(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p.update(program=None, key="queue:1", start=["quick", "--title", "fixture quick"])
    fixture["prices"]["programs"]["queue:1"] = fixture["prices"]["programs"].pop("[ap:EXAMPL]")
    calls = []
    import oc_receipt
    rec_line = oc_receipt.format_receipt(oc_receipt.build_receipt("ok", root="[ap:ROOT01]"))
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": f"✅ root AP-ID: [ap:ROOT01]\n{rec_line}\n", "stderr": "", "error": None})
    # Prose-only output without a Contract C receipt never recovers a root.
    assert loop.started_root({"result": {"exit_code": 0, "stdout": "✅ root AP-ID: [ap:ROOT01]\n"}}) is None
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    _, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert len([args for args in calls if args[0] == "quick"]) == 2
    p["key"], p["queue_place"] = "queue:5", 5
    fixture["prices"]["programs"]["queue:5"] = fixture["prices"]["programs"].pop("queue:1")
    run_fixture(fixture, tmp_path, state=state)
    assert len([args for args in calls if args[0] == "quick"]) == 2


def test_throttle_line_cut_does_not_trigger_seat_stand_or_payback(fixture):
    free_preferred(fixture)
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    p["current"].update(lines=2, since=fixture["now"], seats={
        "implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]})
    row = loop.row_template(p)
    row.update(lines=1, seats=loop.fit_line_counts(p["current"]["seats"], 1))
    result = loop.keep_stable(row, p, fixture["programs"]["language"]["defaults"], fixture["now"])
    assert result["lines"] == 1
    assert result["seats"]["implementers"][0]["lines"] == 1


def test_equal_expiry_uses_speed_before_ladder_order_without_near_tie(fixture):
    free_preferred(fixture)
    seats = fixture["programs"]["programs"][0]["ladders"]["implementers"]["seats"]
    seats[1].update(q=1, tier="preferred")
    for w in fixture["windows"]:
        w["resets_at"] = fixture["now"] + 24 * 3600
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["speed"][seats[1]["seat"]] = 1.001
    pr, _ = problem(fixture)
    assert loop.greedy_fill(pr)["programs"][0]["seats"]["implementers"][0]["agent"] == "glm53sub-max"


def test_autonomous_loop_never_emits_dans_halt_or_stop(fixture, tmp_path, monkeypatch):
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    state["programs"]["[ap:EXAMPL]"]["state"] = "halted"
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda *args: calls.append(args))
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert calls == []
    assert record["actions"] == []
    assert record["allocation"]["programs"][0]["state"] == "halted"


def test_strict_audits_are_pricing_only_even_with_flexible_care(fixture):
    free_preferred(fixture)
    fixture["programs"]["programs"][0]["audit_strict"] = True
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    row = loop.row_template(p)
    row["audit_level"] = "thorough"
    assert loop.change_for(row, p, fixture["now"]) is None
    assert loop.delivered_fields(row, p)["audit_level"] == "standard"


def test_live_intake_accepts_query_list_and_passes_dans_pool_settings(fixture, tmp_path, monkeypatch):
    fixture["programs"]["pools"] = {"claude_reserve_points_a_day": 11, "openrouter_dollars_a_day": 21}
    program_file, usage_file, running_file = (tmp_path / name for name in ("programs.json", "usage.json", "running.json"))
    loop.atomic_json(program_file, fixture["programs"])
    loop.atomic_json(usage_file, {"subscriptions": {"accounts": [{"provider": "openrouter", "id": "openrouter:main"}]}})
    loop.atomic_json(running_file, fixture["running"])
    monkeypatch.setattr(loop, "read_telemetry", lambda *args: {
        "rates": {"rows": []}, "reserve": {"rows": []}, "multipliers": {"rows": []}, "priced_cells": []})
    monkeypatch.setattr(loop, "_launch", lambda args, text=None:
                        [{"billing_account": "main", "spend": 3.25}] if args[:2] == ["usage_db", "query"]
                        else (_ for _ in ()).throw(AssertionError("unexpected launcher command")))
    captured = {}
    def build(usage, **kwargs):
        captured.update(kwargs)
        return fixture["windows"]
    actual = importlib.import_module
    def modules(name):
        if name == "allocator_windows":
            return types.SimpleNamespace(build_windows=build)
        if name == "oc_allocator_price":
            raise ModuleNotFoundError("fixture evaluator absent", name=name)
        return actual(name)
    monkeypatch.setattr(importlib, "import_module", modules)
    args = types.SimpleNamespace(now=fixture["now"], statements=None, programs=str(program_file),
                                 prices=None, windows=None, usage=str(usage_file), running=str(running_file))
    loop.read_live(args, new_state())
    assert captured["cash_spend"] == {"openrouter:main": 3.25}
    assert captured["provider_data"]["defaults"]["claude_reserve_points_a_day"] == 11
    assert captured["provider_data"]["defaults"]["openrouter_dollars_a_day"] == 21


def test_commitment_join_prices_current_work_and_landing_legs_separately(fixture):
    free_preferred(fixture)
    fixture["prices"].pop("committed_p90")
    fixture["prices"].pop("in_flight_p90")
    fixture["prices"]["remaining_hours"] = 1
    fixture["prices"]["running"] = {"sessions": [{
        "sid": "one", "program": "[ap:EXAMPL]", "pool": "chatgpt:personal",
        "seat_role": "implementer", "agent": "sol61-xhigh",
        "model": {"id": "gpt-6.1-sol", "variant": "xhigh"}}]}
    state = seeded(fixture, running=True)
    state["programs"]["[ap:EXAMPL]"]["seats"] = {
        "implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]}
    pr, _ = problem(fixture, state)
    w = next(w for w in pr["windows"] if w["id"] == "chatgpt:personal/weekly")
    assert w["committed_p90"] == pytest.approx(.6)
    assert w["in_flight_p90"] == pytest.approx(.1)
    assert w["in_flight_p90_label"] == "prior"
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"][
        ("gpt-6.1-sol@xhigh", "implementers")]["chatgpt:personal/weekly"]["label"] = "unmeasured"
    pr, _ = problem(fixture, state)
    w = next(w for w in pr["windows"] if w["id"] == "chatgpt:personal/weekly")
    assert w["committed_p90"] == 0 and w["in_flight_p90"] == 0
    assert not pr["programs"][0]["rule"].get("pause")


def test_never_current_seat_with_no_admitted_room_waits_without_readmission(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["ladders"]["implementers"]["seats"] = [p["ladders"]["implementers"]["seats"][1]]
    fixture["windows"][1]["used"] = fixture["windows"][1]["limit"]
    state = seeded(fixture, running=True)
    state.update(mode="acting", acting_on=["*"])
    current = state["programs"]["[ap:EXAMPL]"]
    current.update(lines=2, since=fixture["now"] - 60, last_steer_at=fixture["now"] - 60,
                   running_accounts=["chatgpt:personal"],
                   seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 2}]})
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append((args, text)) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    record, saved, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    assert row["state"] == "waiting" and row["lines"] == 0
    assert row["seats"] == {} and row["wait"]["reason"] == "hard_cap"
    assert calls == []  # the pause is a typed directive commit, never a subprocess steer
    assert "sol61-xhigh is not admitted on the implementers ladder at flexible" in row["why"]
    assert saved["programs"]["[ap:EXAMPL]"]["state"] == "paused"


def test_permission_removal_can_reduce_lines_and_does_not_reuse_last_forbidden_choice(fixture):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["hard"] = True
    old = p["ladders"]["implementers"]["seats"].pop(0)
    state = seeded(fixture, running=True)
    current = state["programs"]["[ap:EXAMPL]"]
    current.update(lines=2, running_accounts=["chatgpt:personal"],
                   seats={"implementers": [{"agent": old["agent"], "seat": old["seat"], "lines": 2}]})
    wid = fixture["windows"][1]["id"]
    # Its bucket can carry one line but not two in period zero.
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"][("glm-5.3@max", "implementers")][wid].update(mean=.3, p90=.3)
    fixture["windows"][1]["resets_at"] = fixture["now"] + 168 * 3600
    # At one third of 950 points / 168 h, six hours buys 11.31 credits.
    fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"][("glm-5.3@max", "implementers")][wid].update(mean=1, p90=1)
    pr, _ = problem(fixture, state)
    last = {"programs": [{"key": p["key"], "state": "running", "lines": 2,
                          "seats": current["seats"], "audit_level": "standard"}]}
    row = loop.decide(pr, last)["programs"][0]
    assert row["state"] == "running" and row["lines"] == 1
    assert row["seats"]["implementers"][0]["agent"] == "glm53sub-max"


def test_empty_admitted_role_names_what_needs_dan(fixture):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p["ladders"]["implementers"]["seats"] = []
    pr, _ = problem(fixture)
    allocation = loop.greedy_fill(pr)
    assert any("no admitted seat for implementer, quick worker" in line for line in allocation["needs_you"])


def test_real_start_refusal_remains_waiting_and_is_not_resent(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    calls = []
    def invoke(args, text=None):
        calls.append(args)
        return {"exit_code": 0 if "--dry-run" in args else 2,
                "stdout": "", "stderr": "start refused", "error": None}
    monkeypatch.setattr(loop, "_launch", invoke)
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    record, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert record["allocation"]["programs"][0]["state"] == "waiting"
    assert state["programs"]["[ap:EXAMPL]"]["state"] == "queued"
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 2


def test_crash_recovers_quick_root_from_receipt_without_another_birth(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    p = fixture["programs"]["programs"][0]
    p.update(program=None, start=["quick", "--title", "fixture"])
    key = "queue:" + loop.digest({"words": p["words"], "start": p["start"]})
    p["key"] = key
    fixture["prices"]["programs"][key] = fixture["prices"]["programs"].pop("[ap:EXAMPL]")
    state = seeded(fixture)
    state["programs"] = {key: state["programs"].pop("[ap:EXAMPL]")}
    state.update(mode="acting", acting_on=["*"])
    calls = []
    import oc_receipt
    rec_line = oc_receipt.format_receipt(oc_receipt.build_receipt("ok", root="[ap:ROOT01]"))
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": f"✅ root AP-ID: [ap:ROOT01]\n{rec_line}\n", "stderr": "", "error": None})
    # Prose-only output without a Contract C receipt never recovers a root.
    assert loop.started_root({"result": {"exit_code": 0, "stdout": "✅ root AP-ID: [ap:ROOT01]\n"}}) is None
    def crash(at):
        if at == "after_action":
            raise RuntimeError("simulated power loss")
    with pytest.raises(RuntimeError):
        run_fixture(fixture, tmp_path, state=state, crash=crash)
    _, saved, _ = run_fixture(fixture, tmp_path, state=state)
    assert len([args for args in calls if args[0] == "quick"]) == 2
    assert any(p.get("started_root") == "[ap:ROOT01]" for p in saved["programs"].values())


def test_audit_only_change_shares_the_six_hour_seat_stand(fixture):
    free_preferred(fixture)
    pr, _ = problem(fixture, seeded(fixture, running=True))
    p = pr["programs"][0]
    p["current"].update(since=fixture["now"], seats={
        "implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]})
    row = loop.row_template(p)
    row.update(seats=copy.deepcopy(p["current"]["seats"]), audit_level="thorough")
    result = loop.keep_stable(row, p, fixture["programs"]["language"]["defaults"], fixture["now"])
    assert result["audit_level"] == p["current"]["audit_level"]
    assert loop.change_for(result, p, fixture["now"]) is None


# ---------------------------------------------------------------------------------------------------
# F2-B: observed execution comes from Room, an unobserved launch is a plan, and Program Core's pause
# is honored. The look's closures and every delivered policy change reach alloc_* through the Allocator.
# ---------------------------------------------------------------------------------------------------

def test_a_saved_state_alone_never_reads_as_running(fixture):
    state = seeded(fixture)                                     # queued, nothing launched, nothing observed
    state["programs"]["[ap:EXAMPL]"]["state"] = "running"      # a state file claiming work
    loop.observe(fixture["programs"], {"sessions": []}, state)
    assert state["programs"]["[ap:EXAMPL]"]["state"] == "planned_running"


def test_an_observed_program_reads_running_and_an_unobserved_launch_reads_planned(fixture):
    program = "[ap:EXAMPL]"
    state = seeded(fixture)
    state["programs"][program].update(lines=1, start_attempted=True)
    loop.observe(fixture["programs"], {"sessions": []}, state)
    assert state["programs"][program]["state"] == "planned_running"
    loop.observe(fixture["programs"], observing(fixture, program), state)
    assert state["programs"][program]["state"] == "running"


def test_a_planned_program_is_never_started_again_and_sends_no_steer(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    state = seeded(fixture)
    state["programs"]["[ap:EXAMPL]"].update(state="running", lines=2, start_attempted=True,
                                             started_root="[ap:EXAMPL]")
    state.update(mode="acting", acting_on=["*"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    record, saved, _ = run_fixture(fixture, tmp_path, state=state)
    row = record["allocation"]["programs"][0]
    assert row["state"] == "planned_running" and row["lines"] == 0
    assert "never started twice" in row["why"]
    assert calls == []
    assert saved["programs"]["[ap:EXAMPL]"]["state"] == "planned_running"


@pytest.mark.parametrize("core,state_expected", [
    ({"paused": True, "status": "paused"}, "paused"),
    ({"unknown": True, "status": "UNKNOWN"}, "waiting"),
])
def test_program_core_pause_and_unknown_state_stop_starts_and_steers(fixture, tmp_path, monkeypatch,
                                                                    core, state_expected):
    free_preferred(fixture)
    state = seeded(fixture)                                     # queued with a start command
    state.update(mode="acting", acting_on=["*"])
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": "", "stderr": "", "error": None})
    running = {"sessions": [], "core_programs": {"[ap:EXAMPL]": core}}
    record, saved, _ = loop.perform_look(fixture["windows"], fixture["programs"], fixture["prices"],
                                         running, state, tmp_path, fixture["now"])
    row = record["allocation"]["programs"][0]
    assert row["state"] == state_expected and row["lines"] == 0
    assert not [args for args in calls if args[0] in ("launch", "quick", "steer")]
    flag = "core_paused" if state_expected == "paused" else "core_unknown"
    assert saved["programs"]["[ap:EXAMPL]"][flag] is True


def test_a_pause_lifting_does_not_make_the_allocator_resume_by_itself(fixture):
    program = "[ap:EXAMPL]"
    state = seeded(fixture)
    paused = {"sessions": [], "core_programs": {program: {"paused": True, "status": "paused"}}}
    loop.observe(fixture["programs"], paused, state)
    assert state["programs"][program]["core_paused"] is True
    loop.observe(fixture["programs"], {"sessions": [], "core_programs": {program: {"paused": False,
                                                                                    "status": "done"}}}, state)
    assert "core_paused" not in state["programs"][program]
    assert state["programs"][program]["state"] == "queued"


def test_one_look_records_global_and_per_program_closures(fixture):
    from engine.alloc import Allocator, read_look
    store = Allocator.memory().store
    writer = Allocator(store)
    pr, _ = problem(fixture, seeded(fixture, running=True))
    pr["programs"][0]["rule"] = {
        "hard": ["zai:main"], "watch": ["claude:work"],
        "closed_routes": {"zai:main": {"reason": "hard_cap", "until": None,
                                       "binding_windows": [], "why": "fixture closes the route"}}}
    rows = loop.record_look(pr, fixture["now"], hard_accounts=["chatgpt:personal"],
                            watch_accounts=["zai:main"], allocator=writer)
    global_look, program_look = read_look(store, "[ap:EXAMPL]")
    assert set(rows) == {"*", "[ap:EXAMPL]"}
    assert global_look["hard_accounts"] == ["chatgpt:personal"]
    assert global_look["watch_accounts"] == ["zai:main"]
    assert global_look["closed_routes"] == {}
    assert global_look["look_at"] == fixture["now"]
    assert program_look["hard_accounts"] == ["zai:main"]
    assert program_look["watch_accounts"] == ["claude:work"]
    assert program_look["closed_routes"]["zai:main"]["reason"] == "hard_cap"


def test_a_look_records_its_closures_before_any_action(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)
    order = []
    actual_record = loop.record_look
    def record(*args, **kwargs):
        order.append("closures")
        return actual_record(*args, **kwargs)
    monkeypatch.setattr(loop, "record_look", record)
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: order.append(args[0]) or
                        {"exit_code": 0, "stdout": "LAUNCHED [ap:ROOT01]", "stderr": "", "error": None})
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    run_fixture(fixture, tmp_path, state=state)
    assert order[0] == "closures" and "launch" in order


def test_a_refused_closure_write_refuses_the_look_before_any_action(fixture, tmp_path, monkeypatch):
    free_preferred(fixture)

    def refuse(*args, **kwargs):
        raise ValueError("the allocator policy store refused this look's closures")

    monkeypatch.setattr(loop, "record_look", refuse)
    calls = []
    monkeypatch.setattr(loop, "_launch", lambda args, text=None: calls.append(args) or
                        {"exit_code": 0, "stdout": "LAUNCHED [ap:ROOT01]", "stderr": "", "error": None})
    state = seeded(fixture)
    state.update(mode="acting", acting_on=["*"])
    with pytest.raises(ValueError, match="refused this look's closures"):
        run_fixture(fixture, tmp_path, state=state)
    assert calls == []


def test_pause_and_run_policies_keep_dans_state_and_clear_the_allocators_own():
    from engine.alloc import Allocator
    store = Allocator.memory().store
    writer = Allocator(store)
    paused = loop.write_policy("[ap:EXAMPL]", {"verb": "pause", "line_summary": "🎛️ ALLOCATOR · pause · mine"},
                               now=100.0, allocator=writer)
    assert (paused["state"], paused["line_summary"], paused["lines_cap"]) == (
        "paused", "🎛️ ALLOCATOR · pause · mine", None)
    assert (paused["source"], paused["updated_by"], paused["updated_at"], paused["version"]) == (
        "allocator_loop", "allocator_loop", 100.0, 1)
    own = loop.write_policy("[ap:EXAMPL]", {"verb": "run", "lines": 2}, allocator=writer)
    assert (own["state"], own["lines_cap"]) == ("active", 2)              # its own pause is cleared
    writer.set_policy("[ap:EXAMPL]", state="paused", source="dan", updated_by="Dan")
    kept = loop.write_policy("[ap:EXAMPL]", {"verb": "run", "lines": 3}, allocator=writer)
    assert (kept["state"], kept["lines_cap"]) == ("paused", 3)            # Dan's pause stands
    writer.set_policy("[ap:EXAMPL]", state="stopped", source="manager", updated_by="Manager")
    assert loop.write_policy("[ap:EXAMPL]", {"verb": "run", "lines": 4}, allocator=writer)["state"] == "stopped"
    writer.set_policy("[ap:EXAMPL]", state="paused", source="allocator_seat", updated_by="allocator_seat")
    assert loop.write_policy("[ap:EXAMPL]", {"verb": "run", "lines": 5}, allocator=writer)["state"] == "active"


def test_a_steers_seats_map_becomes_role_seats_and_a_queue_entry_writes_nothing():
    from engine.alloc import Allocator
    writer = Allocator.memory()
    row = loop.write_policy("[ap:EXAMPL]", {"verb": "run", "seats": {
        "implementers": [{"agent": "sol61-high", "lines": 2}],
        "line A, line B": [{"agent": "kimi31-max"}]}}, allocator=writer)
    assert row["role_seats"] == {"implementers": "sol61-high", "line a": "kimi31-max", "line b": "kimi31-max"}
    assert loop.write_policy("queue:abc", {"verb": "run", "lines": 2}, allocator=writer) is None


def test_room_execution_admits_starting_and_recovering_and_excludes_ended():
    from engine.meta import Meta
    from engine.room import Room
    program = "[ap:W1F2B1]"
    rows = [make_card1(sid, phase=phase, program=program, role="implementer")
            for sid, phase in (("ses_start", "starting"), ("ses_run", "running"),
                               ("ses_rec", "recovering"), ("ses_done", "done"))]
    store = make_meta_store(sessions=rows, programs=[{"handle": program, "kind": "quick"}])
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    envelope = loop.room_execution(room=room, attribution={"sessions": [], "notes": [], "status": "ok"})
    assert envelope["source"] == "room" and envelope["status"] == "ok"
    assert sorted(row["sid"] for row in envelope["sessions"]) == ["ses_rec", "ses_run", "ses_start"]
    assert {row["phase"] for row in envelope["sessions"]} == {"starting", "running", "recovering"}
    assert envelope["core_programs"][program]["paused"] is False
    assert envelope["asOf"] == int(T0 * 1000)


def test_room_execution_joins_seat_attribution_without_letting_it_decide_liveness():
    from engine.meta import Meta
    from engine.room import Room
    program = "[ap:W1F2B1]"
    store = make_meta_store(sessions=[make_card1("ses_run", phase="running", program=program, role="implementer")],
                            programs=[{"handle": program, "kind": "quick"}])
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    envelope = loop.room_execution(room=room, attribution={"status": "ok", "notes": [], "sessions": [
        {"sid": "ses_run", "role": "quick worker", "seat_role": "implementer", "agent": "quick-sol61-high",
         "model": "openai/gpt-6.1-sol#high", "pool": "chatgpt:personal"},
        {"sid": "ses_gone", "role": "quick worker", "pool": "chatgpt:personal"}]})
    assert [row["sid"] for row in envelope["sessions"]] == ["ses_run"]
    assert envelope["sessions"][0]["seat_role"] == "implementer"
    assert envelope["sessions"][0]["agent"] == "quick-sol61-high"
    assert envelope["sessions"][0]["pool"] == "chatgpt:personal"


def test_room_execution_refuses_an_index_the_keeper_never_built():
    from engine.meta import Meta
    from engine.room import Room
    store = Allocator.memory().store
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    with pytest.raises(ValueError, match="index is absent"):
        loop.room_execution(room=room)


def test_a_silent_backend_is_named_rather_than_read_as_no_work():
    from engine.meta import Meta
    from engine.room import Room
    program = "[ap:W1F2B1]"
    store = make_meta_store(sessions=[make_card1("ses_run", phase="running", program=program)],
                            programs=[{"handle": program, "kind": "quick"}], silent_feeds=("claude",))
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    envelope = loop.room_execution(room=room, attribution={"sessions": [], "notes": [], "status": "ok"})
    assert envelope["status"] == "partial"
    assert any(note.startswith("claude live sessions are silent") for note in envelope["notes"])


def test_read_live_refuses_when_the_engine_cannot_observe(fixture, monkeypatch):
    monkeypatch.setattr(loop, "read_json", lambda path: copy.deepcopy(fixture[str(path)]))
    args = types.SimpleNamespace(now=fixture["now"], statements=None, programs="programs", prices="prices",
                                 usage=None, windows="windows", running=None)
    with pytest.raises(ValueError, match="refuses to act on an unknown fleet"):
        loop.read_live(args, {})


def test_a_labelled_running_fixture_bypasses_the_engine(fixture, monkeypatch):
    monkeypatch.setattr(loop, "read_json", lambda path: copy.deepcopy(fixture[str(path)]))
    args = types.SimpleNamespace(now=fixture["now"], statements=None, programs="programs", prices="prices",
                                 usage=None, windows="windows", running="running")
    _, _, _, running, counts, now = loop.read_live(args, {})
    assert running == fixture["running"] and counts == {} and now == fixture["now"]
