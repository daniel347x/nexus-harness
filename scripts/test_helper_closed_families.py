"""A program's closed families bind at helper start (🎛️ Allocator lines [ap:1Z061L] §4 `closed:`): a helper whose family
the program's allocator line closes steps down the helpers ladder [ap:UM3CSW] to the next open family and starts there,
never refused; a program with that family open, and every worker, start exactly as asked."""
import json
from types import SimpleNamespace

import pytest

import oc_common
import oc_posture
import oc_seat
import oc_seat_posture as posture
from engine.switchboard import admission

PROG = "[ap:PROG]"
LADDERS = {"helpers": {     # the seat ladders page's helpers ladder, as it reads today
    "preferred": ["ds41go-flash", "ds41ollama-flash", "ds41cmdcode-flash", "ds41opendesign-flash"],
    "acceptable": ["glm53sub-flash-high", "haiku55-max"],
    "last_resort": ["luna6-high", "sol61-low"],
    "company_facing": {"preferred": ["haiku55-max"], "acceptable": ["sol61-medium"]}}}
FAMILIES = posture.call_families()
LINE = ("🎛️ ALLOCATOR · run · Manager memory built overnight [ap:31RYU5] · closed: go · seats: helper ds41ollama-flash · "
        "why: Go is closed: at its monthly wall · look 2026-12-02 20:55 UTC")


# ---------------------------------------------------------------------------------------------- what a line closes

@pytest.mark.parametrize("value,families", [
    ("go", {"go"}), ("Go, Claude", {"go", "claude"}), (["go"], {"go"}), ("none", set()), ([], set()),
    ("GLM and ChatGPT", {"glm", "chatgpt"}), ("opencode-go", {"go"}), ("z.ai", {"glm"}), ("anthropic", {"claude"}),
])
def test_a_closed_value_names_its_families_in_any_form(value, families):
    assert posture.family_words(value) == families


def test_the_recorded_line_closes_its_closed_list_else_its_last_lines_closed_field():
    assert posture.line_closed({"closed": ["go"], "last_line": LINE.replace("closed: go", "closed: claude")}) == {"go"}
    assert posture.line_closed({"closed": None, "last_line": LINE}) == {"go"}
    assert posture.line_closed({"last_line": LINE}) == {"go"}
    assert posture.line_closed({"last_line": LINE.replace("closed: go", "closed: go, glm")}) == {"go", "glm"}
    assert posture.line_closed({"closed": [], "last_line": LINE}) == set()       # the recorded list wins, even empty
    assert posture.line_closed({"last_line": LINE.replace(" · closed: go", "")}) == set()   # `why: … closed:` is no field
    assert posture.line_closed({"set_aside": ["20:00 · Manager · closed: claude"]}) == set()
    assert posture.line_closed(None) == set()


def test_the_families_closed_are_the_union_of_the_look_and_the_recorded_line(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    (tmp_path / "state.json").write_text(json.dumps({"programs": {PROG: {"rule": {
        "hard": ["claude:personal"], "closed_routes": {"zai:main": {"reason": "hard_cap"}}}}}}), encoding="utf-8")
    closure = posture.closed_families(PROG, recorded=lambda p: [("ConductorState [ap:ST]", {"closed": ["go", "claude"]})])
    assert closure.families == {"claude", "glm", "go"} and closure.warning is None
    assert closure.where["claude"] == ["the allocator's look", "ConductorState [ap:ST]"]
    assert closure.where["go"] == ["ConductorState [ap:ST]"]


def test_no_look_and_an_unreadable_line_close_nothing_and_say_why(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))              # no state.json: the retired loop's look

    def timed_out(program):
        raise TimeoutError("no reply within 10s")
    closure = posture.closed_families(PROG, recorded=timed_out)
    assert closure.families == frozenset()
    assert closure.warning == f"{PROG}'s allocator line in force could not be read (no reply within 10s)"


class FakeWorkflowy:
    def __init__(self, notes, reads):
        self.notes, self.reads = notes, reads

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        self.reads.append(handle)
        return "name", self.notes[handle]


ROOT = '```yaml\nprogram_interface:\n  state: "[ap:ST]"\n  schema_version: 1\n```\n'
STATE = ('```yaml\nconductor_state:\n  version: 3\n  allocator: {state: running, closed: [go], last_line: "old", '
         'set_aside: ["20:00 · Manager · closed: claude"]}\n```\n')
QUICK_ROOT = ('```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n  allocator: {last_line: "'
              + LINE + '"}\n```\n')


def test_the_line_in_force_is_read_from_the_root_then_its_conductor_state(monkeypatch):
    reads = []
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: FakeWorkflowy({PROG: ROOT, "[ap:ST]": STATE}, reads))
    blocks = posture.recorded_blocks(PROG)
    assert reads == [PROG, "[ap:ST]"] and [where for where, _ in blocks] == ["ConductorState [ap:ST]"]
    assert posture.line_closed(blocks[0][1]) == {"go"}                        # set_aside never counts
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: FakeWorkflowy({PROG: QUICK_ROOT}, reads))
    (where, block), = posture.recorded_blocks(PROG)                           # a quick program: quick_state.allocator
    assert where == f"{PROG} quick_state" and posture.line_closed(block) == {"go"}
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: FakeWorkflowy({PROG: "no records here"}, reads))
    with pytest.raises(ValueError, match="no quick_state and no ConductorState"):
        posture.recorded_blocks(PROG)


# ---------------------------------------------------------------------------------------------- the step-down

@pytest.mark.parametrize("closed,agent,passed", [
    ({"go"}, "quick-ds41ollama-flash", ()),                                   # today's case: Go closed, Ollama open
    ({"go", "ollama"}, "quick-ds41cmdcode-flash", ("ds41ollama-flash (ollama closed)",)),
    ({"go", "ollama", "cmdcode", "opendesign"}, "quick-glm53sub-flash-high", None),
    ({"go", "ollama", "cmdcode", "opendesign", "glm"}, "quick-haiku55-max", None),
    ({"go", "ollama", "cmdcode", "opendesign", "glm", "claude"}, "quick-luna6-high", None),
])
def test_the_default_helper_steps_down_to_the_next_open_family(closed, agent, passed):
    rung = posture.step_down("quick-ds41go-flash", closed, LADDERS, FAMILIES)
    assert rung.agent == agent and rung.family not in closed
    assert passed is None or rung.passed == passed


def test_every_rung_closed_is_no_rung():
    assert posture.step_down("quick-ds41go-flash", set(FAMILIES.values()), LADDERS, FAMILIES) is None


def test_a_lower_seat_steps_down_below_itself_first_then_from_the_top():
    assert posture.step_down("quick-ds41cmdcode-flash", {"cmdcode"}, LADDERS, FAMILIES).agent == "quick-ds41opendesign-flash"
    assert posture.step_down("quick-sol61-low", {"chatgpt"}, LADDERS, FAMILIES).agent == "quick-ds41go-flash"
    # off the ladder: from its family's first rung, else from the top
    assert posture.step_down("quick-haiku55-high", {"claude"}, LADDERS, FAMILIES).agent == "quick-luna6-high"
    assert posture.step_down("quick-ds41-flash", {"openrouter"}, LADDERS, FAMILIES).agent == "quick-ds41go-flash"


def test_a_company_facing_program_steps_down_its_own_order():
    assert posture.step_down("quick-ds41go-flash", {"go"}, LADDERS, FAMILIES,
                             company_facing=True).agent == "quick-haiku55-max"
    assert posture.step_down("quick-haiku55-high", {"claude"}, LADDERS, FAMILIES,
                             company_facing=True).agent == "quick-sol61-medium"
    assert posture.step_down("quick-haiku55-high", {"claude", "chatgpt"}, LADDERS, FAMILIES, company_facing=True) is None


def test_rungs_that_cannot_start_are_passed_over_by_name(tmp_path):
    for name, model in (("quick-ds41go-flash", "opencode-go/deepseek-v4.1-flash#max"), ("quick-odd-flash", "nowhere/odd"),
                        ("quick-ds41ollama-flash", "ollama-cloud/deepseek-v4.1-flash#max")):
        (tmp_path / f"{name}.md").write_text(f"---\nmodel: {model}\n---\n", encoding="utf-8")
    ladders = {"helpers": {"preferred": ["ds41go-flash", "missing-flash", "odd-flash", "ds41ollama-flash"]}}
    rung = posture.step_down("quick-ds41go-flash", {"go"}, ladders, FAMILIES, agents=tmp_path)
    assert rung.agent == "quick-ds41ollama-flash"
    assert rung.passed == ("missing-flash (no quick agent file)", "odd-flash (family unknown)")


# ---------------------------------------------------------------------------------------------- the start

def no_workflowy(*a, **k):
    raise AssertionError("a test reached the live Workflowy adapter")


@pytest.fixture
def start(monkeypatch):
    """start_quick offline: every daemon, host and session call faked; the binding's two reads faked per test."""
    seen = {"created": [], "claude": [], "parents": [], "reads": [], "closure": posture.Closure()}
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)      # this file's own binding, with its reads faked below

    def closed(program):
        seen["reads"].append(program)
        return seen["closure"]

    def parent(handle):
        seen["parents"].append(handle)
        return handle, PROG

    monkeypatch.setattr(posture, "closed_families", closed)
    monkeypatch.setattr(posture, "read_ladders", lambda: (LADDERS, "[ap:UM3CSW]"))
    monkeypatch.setattr(oc_seat, "quick_parent", parent)
    monkeypatch.setattr(oc_seat, "socket_name", lambda s: "[ap:SOCKET] 🔧 Helper · legwork", raising=False)
    monkeypatch.setattr(oc_seat, "program_title_source", lambda s: ("[ap:SOCKET] 🔧 Helper · legwork",
                                                                    "dispatch:\n  role: IMPLEMENTER\n", ""))
    monkeypatch.setattr(oc_seat, "Workflowy", no_workflowy)
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket", lambda *a: (True, []))
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "wait_quick_mcp", lambda: None)
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "352")
    monkeypatch.setattr(oc_seat, "conductor_of", lambda p: ("ses_cond", 3) if p else None)
    monkeypatch.setattr(oc_seat, "new_session_id", lambda: "ses_started")
    monkeypatch.setattr(oc_seat, "oc_create_session",
                        lambda **kw: seen["created"].append(kw) or (200, {"id": "ses_started"}))
    monkeypatch.setattr(oc_seat, "send", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_seat.oc_claude, "sessions_on_socket", lambda socket: [])
    real_number = oc_seat.SocketRunNumber
    monkeypatch.setattr(oc_seat, "SocketRunNumber", lambda socket: real_number(socket, spawn=lambda work: work()))
    monkeypatch.setattr(oc_seat.oc_claude, "new_execution_id", lambda: "cc-00000000-0000-0000-0000-000000000001")
    monkeypatch.setattr(oc_seat.oc_claude, "start",
                        lambda **kw: seen["claude"].append(kw) or {"message_uuid": "m1234567", "acknowledged": True})
    monkeypatch.setattr(oc_seat, "compose_quick_prompt",
                        lambda a: {"kind": "test", "text": "offline", "prompt_sha256": "a" * 64})
    monkeypatch.setattr(oc_seat.oc_backend, "claude_launch_choice", lambda **k: {
        "model": "claude-haiku-5-5", "effort": "max", "model_ref": "anthropic/claude-haiku-5-5#max"})
    return seen


@pytest.mark.parametrize("how", [{"parent_seat": "ses_lead"}, {"helper": True, "program": PROG}])
def test_a_helper_on_a_closed_family_steps_down_and_starts_there(start, capsys, how):
    start["closure"] = posture.Closure({"go": ["ConductorState [ap:ST]"]})
    assert oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", **how) == "ses_started"
    created, = start["created"]
    assert created["agent"] == "quick-ds41ollama-flash"
    assert created["model"]["providerID"] == "ollama-cloud" and created["model"].get("variant") == "max"
    assert start["reads"] == [PROG] and len(start["parents"]) == ("parent_seat" in how)   # the lead read once
    out = capsys.readouterr().out
    assert (f"🎛️ {PROG}'s allocator line closes go (ConductorState [ap:ST]): this helper starts on "
            "quick-ds41ollama-flash, the next open rung of the helpers ladder [ap:UM3CSW] (ollama), not "
            "quick-ds41go-flash.") in out
    assert "⚡ QUICK HELPER ses_started · quick-ds41ollama-flash" in out


@pytest.mark.parametrize("closure", [posture.Closure(), posture.Closure({"claude": ["the allocator's look"]})])
def test_the_default_helper_is_unchanged_where_its_family_is_open(start, capsys, closure):
    start["closure"] = closure
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41go-flash" and start["reads"] == [PROG]
    assert "🎛️" not in capsys.readouterr().out


def test_a_worker_is_never_retargeted(start, capsys):
    start["closure"] = posture.Closure({"go": ["ConductorState [ap:ST]"]})
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", program=PROG)
    assert start["created"][0]["agent"] == "quick-ds41go-flash"
    assert start["reads"] == [] and "🎛️" not in capsys.readouterr().out   # no closed-family read for a worker


def test_an_unreadable_line_starts_the_helper_as_asked_with_one_warning(start, capsys):
    start["closure"] = posture.Closure(warning=f"{PROG}'s allocator line in force could not be read (no reply within 10s)")
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41go-flash"
    warnings = [line for line in capsys.readouterr().out.splitlines() if "⚠️🎛️" in line]
    assert warnings == [f"⚠️🎛️ {PROG}'s allocator line in force could not be read (no reply within 10s): "
                        "quick-ds41go-flash starts as asked."]


def test_every_rung_closed_stops_loudly_and_starts_nothing(start):
    start["closure"] = posture.Closure({f: ["ConductorState [ap:ST]"] for f in set(FAMILIES.values())})
    with pytest.raises(SystemExit, match="no rung of the helpers ladder \\[ap:UM3CSW\\] is on an open family"):
        oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"] == [] and start["claude"] == []


def test_a_step_down_may_cross_to_claude_code(start):
    start["closure"] = posture.Closure({f: ["ConductorState [ap:ST]"] for f in ("go", "ollama", "cmdcode", "opendesign",
                                                                                 "glm")})
    sid = oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert sid.startswith("cc-") and start["created"] == []
    launched, = start["claude"]
    assert (launched["agent"], launched["role"], launched["parent"]) == ("quick-haiku55-max", "helper", "ses_lead")
    assert start["parents"] == ["ses_lead"]                                   # one read of the lead, both backends


def test_oc_sh_seat_quick_helper_binds_through_the_same_start(start, monkeypatch):
    start["closure"] = posture.Closure({"go": ["ConductorState [ap:ST]"]})
    monkeypatch.setattr(oc_seat, "seal_warning", lambda program: None)
    a = SimpleNamespace(agent="quick-ds41go-flash", socket="[ap:SOCKET]", program=PROG, helper=True, parent_seat=None,
                        no_wait=True, title=None, model=None, variant=None, target=None, force=False, row=None,
                        line=None, map=None, no_map=False, fork_from=None, before=None, fork_self=False)
    assert oc_seat.cmd_quick(a) == 0
    assert start["created"][0]["agent"] == "quick-ds41ollama-flash"


# ---------------------------------------------------------------------------------------------- the engine's admission

@pytest.fixture
def admit(tmp_path, monkeypatch):
    """admission.read offline: the look is a state.json closing Go; the status page, bands, ladder and lines faked."""
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    (tmp_path / "state.json").write_text(json.dumps({"programs": {PROG: {"rule": {"hard": ["opencode-go:main"]}}}}),
                                         encoding="utf-8")
    monkeypatch.setattr(admission, "_note", lambda handle: "")
    monkeypatch.setattr(oc_posture, "parse_queue", lambda note: {"entries": []})
    monkeypatch.setattr(posture, "read_bands", lambda: ({"go": "wall", "ollama": "cold"}, "21:00 UTC", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: (LADDERS, "[ap:UM3CSW]"))
    monkeypatch.setattr(admission, "_lines", lambda program, rule: (2, ["implementer"]))
    monkeypatch.setattr(admission, "_running", lambda program, roles: 0)
    return tmp_path


def commitment(*flags):
    return {"program": PROG, "agent": "quick-ds41go-flash", "command": [
        "quick", "--agent", "quick-ds41go-flash", "--socket", "[ap:S]", "--program", PROG, *flags, "--no-wait"]}


def test_admission_still_refuses_a_worker_on_a_closed_family(admit):
    assert admission.read(commitment()) == (False, f"the allocator has go closed for {PROG} (opencode-go:main)")


@pytest.mark.parametrize("flags", [("--helper",), ("--parent-seat", "ses_lead"), ("--parent-seat=ses_lead",)])
def test_admission_steps_a_helper_commitment_down_instead(admit, flags):
    ok, found = admission.read(commitment(*flags))
    assert ok and found == ("0 of 2 implementer line(s) in use · ollama cold · the helper steps down from "
                            f"quick-ds41go-flash to quick-ds41ollama-flash (the allocator has go closed for {PROG} "
                            "(opencode-go:main))")


def test_admission_names_a_helper_commitment_with_no_open_rung(admit):
    (admit / "state.json").write_text(json.dumps({"programs": {PROG: {"rule": {
        "hard": [f"{account}:main" for account in oc_posture.METER_FAMILIES]}}}}), encoding="utf-8")
    ok, found = admission.read(commitment("--helper"))
    assert not ok and found.endswith("no rung of the helpers ladder is on an open family: no helper seat to start")
