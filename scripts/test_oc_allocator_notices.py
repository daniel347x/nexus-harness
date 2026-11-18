"""Manager hysteresis observes looks, not delivery retries or allocation changes."""
import copy
import re

import pytest

import oc_allocator_loop as loop
from oc_allocator_cockpit import _local_times
from oc_steer import MANAGER_CAP


@pytest.fixture
def notices(monkeypatch, tmp_path):
    sent = []

    def record_action(record, path, action, *, execute=False):
        if execute:
            action["receipt"] = {"delivery_state": "delivered"}
            action["result"] = {}
            sent.append(copy.deepcopy(action))
        record["actions"].append(action)

    def forbidden(*args, **kwargs):
        raise AssertionError("a notice test attempted a real launcher call")

    monkeypatch.setattr(loop, "record_action", record_action)
    monkeypatch.setattr(loop, "_launch", forbidden)

    def observe(state, number, present, *, kind="overhead_notice", margins=None, at=None):
        record = {"look": at if at is not None else 1000 + number * 900, "actions": [],
                  "allocation": {"mode": "dry_run", "needs_you": [], "notes": []},
                  "manager_notice_margins": margins or {}}
        for key in present:
            loop.manager_notice(record, tmp_path / "look.json", {
                "id": f"{key}-{number}", "key": key, "kind": kind, "at": record["look"],
                "pool": "claude", "decision_kind": "recommendation", "mode": "dry_run",
                "text": f"{key}: the Conductor overruns its bucket.",
                "signature": {"seat": "opus55-xhigh"}})
        loop.flush_manager_notices(record, tmp_path / "look.json", state)
        return record

    return observe, sent


def test_flapping_recommendation_sends_nothing(notices):
    observe, sent = notices
    state = loop.initial_state()
    for number, present in enumerate((["over"], [], ["over"], [])):
        observe(state, number, present)
    assert sent == []


def test_two_consecutive_looks_send_once_and_never_resend(notices):
    observe, sent = notices
    state = loop.initial_state()
    first = observe(state, 0, ["over"])
    assert sent == [] and first["allocation"]["needs_you"] == []
    observe(state, 1, ["over"])
    assert len(sent) == 1 and "New:" in sent[0]["text"]
    observe(state, 2, ["over"])
    assert len(sent) == 1


def test_overrun_past_five_percent_is_immediate_but_clear_holds_two_hours(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"], margins={"over": {"new": .051}})
    assert len(sent) == 1
    for number in range(1, 9):
        observe(state, number, [], margins={"over": {"clear": 114.9}})
        assert len(sent) == 1
    observe(state, 9, [], margins={"over": {"clear": 114.9}})
    assert len(sent) == 2 and "Cleared:" in sent[-1]["text"]
    observe(state, 10, [])
    assert len(sent) == 2


def test_a_clear_must_hold_two_hours_and_a_flap_cancels_it(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"], margins={"over": {"new": .06}})
    observe(state, 1, [])
    assert len(sent) == 1
    observe(state, 2, ["over"])
    assert len(sent) == 1
    observe(state, 3, [])
    assert len(sent) == 1
    for number in range(4, 11):
        observe(state, number, [])
        assert len(sent) == 1
    observe(state, 11, [])
    assert len(sent) == 2 and "Cleared:" in sent[-1]["text"]
    observe(state, 12, [])
    assert len(sent) == 2


@pytest.mark.parametrize("kind", ["login_notice", "later_kind"])
def test_a_kind_without_a_bucket_margin_uses_two_looks(notices, kind):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["other"], kind=kind, margins={"other": {"new": 100}})
    assert sent == []
    observe(state, 1, ["other"], kind=kind)
    assert len(sent) == 1
    observe(state, 2, [], kind=kind, margins={"other": {"clear": 100}})
    assert len(sent) == 1
    observe(state, 3, [], kind=kind)
    assert len(sent) == 2


def test_the_same_look_does_not_count_as_two_observations(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"])
    observe(state, 0, ["over"])
    assert sent == []
    observe(state, 1, ["over"])
    assert len(sent) == 1


def test_other_notice_pending_metadata_keeps_its_original_bytes(notices):
    observe, _ = notices
    state = loop.initial_state()
    record = observe(state, 0, ["other"], kind="login_notice")
    signature = record["manager_recommendations"]["other"]["signature"]
    assert record["manager_notice_pending"] == {
        "other": {"signature": signature, "count": 1}}
    observe(state, 1, ["other"], kind="login_notice")
    cleared = observe(state, 2, [], kind="login_notice")
    assert cleared["manager_notice_pending"] == {
        "other": {"signature": None, "count": 1}}


def test_row46_lumpy_hover_sends_one_new_then_one_sustained_clear(notices):
    """Large reload debits must not bypass recovery hysteresis."""
    observe, sent = notices
    state = loop.initial_state()
    for number, (present, margin) in enumerate([
            (True, .19), (True, 6.10), (False, 2.0), (False, 8.0),
            (True, 114.9), (False, .20), (True, 6.10), (False, 15.0),
            (True, .19), (False, 6.10), (False, 114.9), (True, .20)]):
        observe(state, number, ["over"] if present else [],
                margins={"over": {"new" if present else "clear": margin}})
    assert len(sent) == 1 and sent[0]["changes"]["new"] == ["over"]
    for number in range(12, 25):
        observe(state, number, [], margins={"over": {"clear": 114.9}})
    assert len(sent) == 2 and sent[-1]["changes"]["cleared"] == ["over"]


# Saved MDQ6N8 / claude:third observations, 17 Nov 05:00Z through 12:45Z.
# Missing margins are real: earlier looks predate Leg 20 and absent causes
# often have no balance row. The live presence series is not a ±5% invention.
ROW46_LIVE = [
    (1794891640.2947268, False, None),
    (1794892518.8858647, True, None),
    (1794893440.2446244, True, None),
    (1794894300.776414, False, None),
    (1794895237.1746793, True, None),
    (1794896140.2370508, True, None),
    (1794897040.234205, False, None),
    (1794897917.2322454, True, None),
    (1794898840.239939, True, None),
    (1794899740.2387788, False, None),
    (1794900640.3279388, True, .9030429927562449),
    (1794901540.2215595, False, None),
    (1794902441.0641408, True, 1.1568125623802088),
    (1794903340.2305305, True, 1.5158615853531803),
    (1794904240.2429981, True, 1.9643821268778598),
    (1794905112.9744072, False, None),
    (1794906040.2504086, True, 3.3589807740458593),
    (1794906940.249473, False, None),
    (1794907840.222588, False, None),
    (1794908729.9554977, False, None),
    (1794909640.279361, True, 2.903276825927731),
    (1794910540.257859, True, 3.892570208522713),
    (1794911440.2143872, False, None),
    (1794912339.9404197, False, None),
    (1794913239.9226556, False, None),
    (1794914129.9419322, False, None),
    (1794915030.398041, False, None),
    (1794915926.54371, False, None),
    (1794916840.2085166, False, None),
    (1794917740.1989653, False, None),
    (1794918640.2323139, False, None),
    (1794919540.2397897, False, None),
]


def test_row46_saved_live_hover_sends_at_most_one_new_and_one_clear(notices):
    observe, sent = notices
    state = loop.initial_state()
    for number, (at, present, margin) in enumerate(ROW46_LIVE):
        observe(state, number, ["over"] if present else [], at=at,
                margins={"over": {"new": margin}} if margin is not None else {})
    assert [action["changes"] for action in sent] == [
        {"new": ["over"], "changed": [], "cleared": []},
        {"new": [], "changed": [], "cleared": ["over"]}]


ROW58_LOGINS = [
    {
        "pool": "chatgpt", "selected": "personal", "target": "work",
        "why": (
            "personal has no pool room to its 95% line in chatgpt:personal/weekly after p90 "
            "standing, in-flight and new work; work has the earliest reset with room for the "
            "coming period's fleet work and resets at Tue 24 Nov 13:17 EST, and a switch moves "
            "every running GPT session; ChatGPT moves from personal to work: personal has no "
            "pool room to its 95% line in chatgpt:personal/weekly after p90 standing, in-flight "
            "and new work; work has the earliest reset with room for the fleet, and a switch "
            "moves every running GPT session; the first acting look is a period edge"),
    },
    {
        "pool": "claude", "selected": "personal", "target": "third",
        "why": (
            "the solver period-0 plan selects claude:third for 4.79383e-05 new seat-hours; it "
            "carries the most new Claude work, ties by earliest reset; third resets at Sun 22 "
            "Nov 02:00 EST; personal resets at Sun 22 Nov 16:00 EST; personal reached its hard "
            "cap on claude:personal/weekly after in-flight work, commitments and reserve; "
            "reference pool reading: third has pool room (the plan, not this reading, selects "
            "the login); Holding claude:personal: conversation view would wait (0 instead of "
            "2 lines); the login stand yields; personal reached its hard cap on "
            "claude:personal/weekly after in-flight work, commitments and reserve"),
    },
]


@pytest.fixture
def row58(notices, tmp_path):
    """Reconstruct the two login items in the saved 18:15:40Z, 1,730-character batch."""
    _, sent = notices
    record = {"look": 1794939340.2121403, "actions": [],
              "allocation": {"mode": "dry_run", "needs_you": [], "notes": []}}
    path = tmp_path / "2026-11-17T18-15-40.212140Z.json"
    for number, fields in enumerate(ROW58_LOGINS):
        loop.login_notice(record, path, {
            **fields, "id": f"row58-{number}", "at": record["look"],
            "decision_kind": "recommendation", "mode": "dry_run"}, set())
    original = _local_times("Seat allocator · dry run · recommendations changed\nNew:\n" +
                            "\n".join("- " + record["manager_recommendations"][key]["text"]
                                      for key in sorted(record["manager_recommendations"])))
    assert len(original) == 1730
    state = loop.initial_state()
    state["manager_notice_candidates"] = {
        "schema": "allocator-manager-candidates/1", "look": record["look"] - 900,
        "items": {key: {"signature": copy.deepcopy(item["signature"]), "count": 1}
                  for key, item in record["manager_recommendations"].items()}}
    return record, path, state, sent


def test_row58_saved_1730_character_batch_keeps_both_decisions_and_record_pointer(row58):
    record, path, state, sent = row58
    before = copy.deepcopy(record["allocation"])
    loop.flush_manager_notices(record, path, state)
    assert len(sent) == 1 and len(sent[0]["text"]) <= MANAGER_CAP
    text = sent[0]["text"]
    assert "New:" in text and str(path) in text
    assert "Would switch ChatGPT personal → work" in text
    assert "Would switch new Claude work personal → third" in text
    assert "bash scripts/oc.sh chatgpt_accounts use work --json --timeout 10 --probe-timeout 60" in text
    assert "bash scripts/oc.sh claude_accounts use third --json" in text
    assert record["allocation"] == before
    assert sent[0]["recommendations"] == state["last_manager_notice"]["recommendations"]
    record["look"] += 900
    loop.flush_manager_notices(record, path, state)
    assert len(sent) == 1


def test_row58_more_decisions_than_budget_keeps_whole_prefix_and_exact_remainder(notices, tmp_path):
    _, sent = notices
    record = {"look": 1000, "actions": [],
              "allocation": {"mode": "dry_run", "needs_you": [], "notes": []}}
    path = tmp_path / "overflow.json"
    texts = [f"Program {number:02}: move its Conductor to an acceptable seat; " +
             "the complete decision remains on this one line." for number in range(30)]
    for number, text in enumerate(texts):
        loop.manager_notice(record, path, {
            "id": str(number), "key": f"future:{number:02}", "kind": "future_notice", "text": text})
    state = loop.initial_state()
    loop.flush_manager_notices(record, path, state)
    record["look"] += 900
    loop.flush_manager_notices(record, path, state)
    assert len(sent) == 1 and len(sent[0]["text"]) <= MANAGER_CAP
    text = sent[0]["text"]
    included = [line[2:] for line in text.splitlines() if line.startswith("- ")]
    assert included and included == texts[:len(included)]
    assert str(path) in text
    assert re.search(rf"\b{len(texts) - len(included)} more decision lines\b", text)
    assert len(sent[0]["recommendations"]) == len(texts)


def test_a_batch_at_the_steer_cap_is_byte_identical_without_a_pointer(notices, tmp_path):
    _, sent = notices
    record = {"look": 1000, "actions": [],
              "allocation": {"mode": "dry_run", "needs_you": [], "notes": []}}
    prefix = "Seat allocator · dry run · recommendations changed\nNew:\n- "
    text = "Explain " + "x" * (MANAGER_CAP - len(prefix) - len("Explain .")) + "."
    loop.manager_notice(record, tmp_path / "fits.json", {
        "id": "fits", "key": "fits", "kind": "future_notice", "text": text})
    state = loop.initial_state()
    loop.flush_manager_notices(record, tmp_path / "fits.json", state)
    record["look"] += 900
    loop.flush_manager_notices(record, tmp_path / "fits.json", state)
    assert sent[0]["text"] == prefix + text
    assert len(sent[0]["text"]) == MANAGER_CAP


def test_compact_refusal_is_remembered_without_retry_and_keeps_the_full_journal(row58, monkeypatch):
    record, path, state, _ = row58
    attempted = []

    def refuse(record, path, action, *, execute=False):
        record["actions"].append(action)
        if execute:
            attempted.append(copy.deepcopy(action))
            action["receipt"] = {"delivery_state": "not sent"}
            action["result"] = {"stdout": "REFUSED: no Manager is on duty. Nothing sent."}

    monkeypatch.setattr(loop, "record_action", refuse)
    recommendations = copy.deepcopy(record["manager_recommendations"])
    loop.flush_manager_notices(record, path, state)
    ident = state["last_manager_notice"]["id"]
    record["look"] += 900
    loop.flush_manager_notices(record, path, state)
    assert len(attempted) == 1 and len(attempted[0]["text"]) <= MANAGER_CAP
    assert state["last_manager_notice"]["id"] == ident
    assert state["last_manager_notice"]["recommendations"] == recommendations
    assert state["last_manager_notice"]["receipt"]["delivery_state"] == "not sent"
    assert any("never resent" in line for line in record["allocation"]["needs_you"])


def test_long_login_explanations_cannot_displace_the_approved_commands(notices, tmp_path):
    _, sent = notices
    record = {"look": 1794939340.2121403, "actions": [],
              "allocation": {"mode": "dry_run", "needs_you": [], "notes": []}}
    path = tmp_path / "long-explanations.json"
    for number, fields in enumerate(ROW58_LOGINS):
        loop.login_notice(record, path, {
            **fields, "id": f"long-{number}", "at": record["look"],
            "why": "The complete explanation is retained in the look. " * 50,
            "decision_kind": "recommendation", "mode": "dry_run"}, set())
    assert all("approved" not in item["text"] for item in record["manager_recommendations"].values())
    state = loop.initial_state()
    loop.flush_manager_notices(record, path, state)
    record["look"] += 900
    loop.flush_manager_notices(record, path, state)
    assert len(sent) == 1 and len(sent[0]["text"]) <= MANAGER_CAP
    assert "bash scripts/oc.sh chatgpt_accounts use work --json --timeout 10 --probe-timeout 60" in sent[0]["text"]
    assert "bash scripts/oc.sh claude_accounts use third --json" in sent[0]["text"]
    assert str(path) in sent[0]["text"]


@pytest.fixture
def row63(notices, tmp_path):
    """The 01:00Z conversation view balance is history, not a live seat."""
    _, sent = notices
    key, account = "[ap:6MU3WV]", "claude:personal"
    window = {"id": account + "/weekly", "account": account, "pool": "claude",
              "kind": "weekly", "scope": "account"}
    seat = {"agent": "conductor", "seat": "claude-opus-5-5@xhigh", "q": 1}
    program = {
        "key": key, "program": key, "words": "conversation view",
        "ladders": {"conductor": {"roles": ["Conductor"], "seats": [
            {**seat, "routes": [{"agent": "conductor", "pool": "claude"}]}]}},
        "current": {"seats": {"conductor": seat}, "logins": {"claude": "personal"}},
        "overhead_seat_hours_per_hour": {"conductor": 1},
        "rule": {
            "overhead_balances": [{"window": window["id"], "account": account,
                                   "balance_hours": -20.31405374840186, "bucket_hours": 24}],
            "overhead_overruns": [{"window": window["id"], "account": account,
                                   "pool": "claude", "seats": [seat["seat"]]}]}}
    problem = {"programs": [program], "windows": [window]}
    state = loop.initial_state()
    state["programs"][key] = {"overhead_seats": {window["id"]: [seat["seat"]]}}
    record = {"look": 1794963640.201476, "actions": [],
              "allocation": {"mode": "dry_run", "needs_you": [], "notes": [],
                             "programs": [{"key": key, "lines": 2}]}}
    return record, tmp_path / "row63.json", problem, state, sent


def run_row63_notice(row63, monkeypatch, sessions):
    """Inject the look envelope through the production caller's notice seam."""
    record, path, problem, state, sent = row63
    import inspect
    # The base owner has no running input. This lets the same fixture prove red
    # on that owner rather than failing only because its signature changed.
    options = {}
    if "running" in inspect.signature(loop.perform_overhead_notices).parameters:
        options = {"running": {"sessions": sessions}, "state": state,
                   "compiled_roots": {problem["programs"][0]["key"]:
                                      problem["programs"][0]["program"]}}
    before = copy.deepcopy(problem)
    decisions = copy.deepcopy(record["allocation"]["programs"])
    loop.perform_overhead_notices(record, path, problem, [], {}, **options)
    loop.flush_manager_notices(record, path, state)
    assert problem == before
    assert record["allocation"]["programs"] == decisions
    margin = record["manager_notice_margins"]["manager:overhead:[ap:6MU3WV]:claude:personal"]
    assert margin["new"] == pytest.approx(20.31405374840186 / 24)
    return record, sent


@pytest.mark.parametrize("sessions", [[], [{"program": "another program"}], [{"program": None}]])
def test_row63_no_live_session_has_no_overrun_line_or_notice(row63, monkeypatch, sessions):
    record, sent = run_row63_notice(row63, monkeypatch, sessions)
    assert record["allocation"]["needs_you"] == []
    assert record["overhead_comparisons"] == {}
    assert not record.get("manager_recommendations") and sent == []


@pytest.mark.parametrize("identity", ["key", "compiled root", "started root"])
def test_row63_live_conductor_keeps_the_existing_line_and_notice(row63, monkeypatch, identity):
    record, _, problem, state, _ = row63
    program = problem["programs"][0]
    if identity == "compiled root":
        program["program"] = "[ap:COMPILED]"
        root = program["program"]
    elif identity == "started root":
        state["programs"][program["key"]]["started_root"] = "[ap:STARTED]"
        root = "[ap:STARTED]"
    else:
        root = program["key"]
    record, sent = run_row63_notice(row63, monkeypatch, [
        {"program": root, "role": "Conductor", "pool": "claude:personal"}])
    line = ("conversation view: claude:personal Conductor claude-opus-5-5@xhigh "
            "overruns its bucket with line-independent spend; no implementer line is cut for it; "
            "the Manager can move that Conductor seat")
    assert record["allocation"]["needs_you"] == [line]
    assert len(sent) == 1 and line + "." in sent[0]["text"]
    assert sent[0]["changes"] == {
        "new": ["manager:overhead:[ap:6MU3WV]:claude:personal"],
        "changed": [], "cleared": []}


@pytest.mark.parametrize("current", ["no current seat", "another account"])
def test_row63_live_program_cannot_recommend_its_history_seat(row63, monkeypatch, current):
    program = row63[2]["programs"][0]
    if current == "no current seat":
        program["current"]["seats"] = {}
    else:
        program["current"]["logins"]["claude"] = "third"
    record, sent = run_row63_notice(row63, monkeypatch, [
        {"program": program["key"], "role": "implementer"}])
    assert record["allocation"]["needs_you"] == []
    assert not record.get("manager_recommendations") and sent == []
