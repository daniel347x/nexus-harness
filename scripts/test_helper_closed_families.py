"""A program's closed families bind at helper start (🎛️ Allocator lines [ap:1Z061L] §4 `closed:`); ordinary DeepSeek
subscription names choose by room before a start, while --model preserves a deliberate pool unless closed.
Company-facing and non-DeepSeek choices remain unchanged. A worker start (`oc.sh seat quick`, [ap:9DRRZU]) reads the
same closed set once: its warning names a closed family and never recommends one, and a DeepSeek pool its program
closes moves by room to another open pool, or nothing starts. The engine's admission reads
the same live closed set: a worker on a closed family is refused, a helper steps down, and a recorded line it cannot
read fails the commitment, named (inside a keeper pass, a Workflowy that does not answer that line, the status page or
the program's policy decides nothing)."""
import json
import re
import threading
import time
from types import SimpleNamespace

import pytest
import yaml

import oc_common
import oc_posture
import oc_seat
import oc_seat_posture as posture
import oc_view
import workflowy_invocation as I
from engine.switchboard import admission, checks
from test_engine_deadline import Daemon, serving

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


class Unanswered(FakeWorkflowy):
    """A Workflowy that does not answer in time: every read fails as the bounded read's timeout does."""

    async def read_note(self, handle):
        self.reads.append(handle)
        raise TimeoutError("no reply within 10s")


REAL_CLOSED = posture.closed_families          # before the start fixture replaces it
LADDERS_NOTE = "```yaml\n" + yaml.safe_dump({"seat_ladders": LADDERS}, sort_keys=False) + "```\n"
REOPENED = STATE.replace("closed: [go]", "closed: []")


def test_a_failed_read_binds_a_helper_to_the_line_as_last_read_live(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: FakeWorkflowy({PROG: ROOT, "[ap:ST]": STATE}, []))
    posture.recorded_blocks(PROG)                                             # an earlier start read the line live

    def timed_out(program):
        raise TimeoutError("no reply within 10s")
    helper = REAL_CLOSED(PROG, recorded=timed_out, last_known=True)
    assert helper.families == {"go"}
    (source,) = helper.where["go"]
    assert source.startswith("ConductorState [ap:ST], as last read ") and source.endswith(" UTC")
    assert helper.warning.startswith(f"{PROG}'s allocator line in force could not be read (no reply within 10s); "
                                     "its line as last read live, ")
    worker = REAL_CLOSED(PROG, recorded=timed_out)                            # Desk-213: a worker's stays as it was
    assert worker.families == frozenset()
    assert worker.warning == f"{PROG}'s allocator line in force could not be read (no reply within 10s)"
    never = REAL_CLOSED("[ap:OTHER]", recorded=timed_out, last_known=True)    # never read here: closes nothing, named
    assert never.families == frozenset()
    assert never.warning == "[ap:OTHER]'s allocator line in force could not be read (no reply within 10s)"
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: FakeWorkflowy({PROG: ROOT, "[ap:ST]": REOPENED}, []))
    posture.recorded_blocks(PROG)                                             # the line reopens go, read live
    assert REAL_CLOSED(PROG, recorded=timed_out, last_known=True).families == frozenset()


def test_a_failed_ladder_read_uses_the_ladders_page_as_last_read_live(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))                   # no statements.json: no compile's copy
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: FakeWorkflowy({"[ap:UM3CSW]": LADDERS_NOTE}, []))
    live, source = posture._read_ladders_block()
    assert source == "[ap:UM3CSW]" and live["seat_ladders"] == LADDERS
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: Unanswered({}, []))
    kept, source = posture._read_ladders_block()
    assert kept == live and source.startswith("[ap:UM3CSW] (as last read live ") and source.endswith(" UTC)")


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


@pytest.mark.parametrize("bands,closed,expected", [
    ({"go": "wall", "ollama": "cold", "cmdcode": "cold", "opendesign": "cold"}, set(), "ds41ollama-flash"),
    ({"go": "on line", "ollama": "hot", "cmdcode": "cold", "opendesign": "on line"}, set(), "ds41cmdcode-flash"),
    ({"go": "on line", "ollama": "on line", "cmdcode": "on line", "opendesign": "cold"}, set(), "ds41opendesign-flash"),
    (dict.fromkeys(("go", "ollama", "cmdcode", "opendesign"), "cold"), set(), "ds41go-flash"),
    (dict.fromkeys(("go", "ollama", "cmdcode", "opendesign"), "cold"), {"go", "ollama"}, "ds41cmdcode-flash"),
    ({"go": "wall", "ollama": "wall", "cmdcode": "hot", "opendesign": "wall"}, set(), "ds41cmdcode-flash"),
    ({"go": None, "ollama": "hot"}, set(), "ds41ollama-flash"),
    (dict.fromkeys(("go", "ollama", "cmdcode", "opendesign"), "wall"), set(), "glm53sub-flash-high"),
])
def test_deepseek_pools_use_the_coldest_open_band_then_ladder_order(bands, closed, expected):
    # Asking for a lower pool does not turn ladder ties into requested-route preference.
    rung = posture.step_down("quick-ds41opendesign-flash", closed, LADDERS, FAMILIES, bands=bands)
    assert rung.agent == f"quick-{expected}"


def test_stale_login_room_cannot_make_ollama_win_the_helper_ladder(tmp_path, monkeypatch):
    from test_oc_posture import HOUR, M1, build, seed_meter
    import usage_db_store

    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "absent-subscriptions.json"))
    with usage_db_store.connect(tmp_path / "usage.sqlite") as conn:
        seed_meter(conn, "ollama", "default", "monthly", [(M1 - 7 * 24 * HOUR, 19.8)],
                   resets=M1 + 350 * HOUR)
        seed_meter(conn, "ollama", "main", "monthly", [(M1 - 6 * HOUR, 48.8), (M1, 50.0)],
                   resets=M1 + 350 * HOUR)
        for provider, account, window in (("opencode-go", "go", "monthly"),
                                          ("commandcode", "commandcode", "monthly"),
                                          ("opendesign", "main", "weekly")):
            seed_meter(conn, provider, account, window, [(M1, 94 if provider == "opencode-go" else 0)],
                       resets=M1 + 100 * HOUR)
        conn.commit()
        report = build(conn)
    conn.close()
    bands = {row["family"]: row["band"] for row in report["families"]}
    assert bands == {"go": "wall", "ollama": "hot", "cmdcode": "cold", "opendesign": "cold"}
    rung = posture.step_down("quick-ds41go-flash", set(), LADDERS, FAMILIES, bands=bands)
    assert rung.agent == "quick-ds41cmdcode-flash"
    assert "ds41ollama-flash (ollama hot)" in rung.passed
    # If that pool has no fresh reading, its unknown band is not invented cold room either.
    rung = posture.step_down("quick-ds41go-flash", set(), LADDERS, FAMILIES,
                             bands={**bands, "ollama": None})
    assert rung.agent == "quick-ds41cmdcode-flash"


def test_company_facing_uses_its_own_ladder_not_cold_deepseek_pools():
    rung = posture.step_down("quick-ds41go-flash", set(), LADDERS, FAMILIES, company_facing=True,
                             bands=dict.fromkeys(("go", "ollama", "cmdcode", "opendesign"), "cold"))
    assert rung.agent == "quick-haiku55-max"


def test_one_unlaunchable_cold_pool_does_not_hide_another_pool_with_room(tmp_path):
    (tmp_path / "quick-ds41go-flash.md").write_text("model: opencode-go/deepseek-v4.1-flash#max\n")
    (tmp_path / "quick-ds41ollama-flash.md").write_text("model: ollama-cloud/deepseek-v4.1-flash#max\n")
    rung = posture.step_down("quick-ds41go-flash", set(), LADDERS, FAMILIES, agents=tmp_path,
                             bands={"go": "wall", "ollama": "hot", "cmdcode": "cold", "opendesign": "cold"})
    assert rung.agent == "quick-ds41ollama-flash"


# ---------------------------------------------------------------------------------------------- the start

def no_workflowy(*a, **k):
    raise AssertionError("a test reached the live Workflowy adapter")


@pytest.fixture
def start(monkeypatch):
    """start_quick offline: every daemon, host and session call faked; the binding's two reads faked per test."""
    seen = {"created": [], "claude": [], "parents": [], "reads": [], "closure": posture.Closure(),
            "bands": dict.fromkeys(posture.DEEPSEEK_POOLS, "cold")}
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)      # this file's own binding, with its reads faked below

    def closed(program, **how):
        seen["reads"].append(program)
        seen.setdefault("how", []).append(how)
        return seen["closure"]

    def parent(handle):
        seen["parents"].append(handle)
        return handle, PROG

    monkeypatch.setattr(posture, "closed_families", closed)
    monkeypatch.setattr(posture, "read_bands", lambda: (seen["bands"], "21:00 UTC", None))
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
    assert f"🎛️ {PROG}'s allocator line closes go (ConductorState [ap:ST]): this helper starts on " in out
    assert "quick-ds41ollama-flash (ollama cold): coldest open DeepSeek pool, ladder order breaks ties" in out
    assert out.count("🎛️") == 1
    assert "⚡ QUICK HELPER ses_started · quick-ds41ollama-flash" in out


@pytest.mark.parametrize("closure", [posture.Closure(), posture.Closure({"claude": ["the allocator's look"]})])
def test_the_default_helper_wins_equal_cold_bands_with_one_explanation(start, capsys, closure):
    start["closure"] = closure
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41go-flash" and start["reads"] == [PROG]
    out = capsys.readouterr().out
    assert out.count("🎛️") == 1 and "ladder order breaks ties" in out


def test_a_worker_is_never_retargeted(start, capsys):
    start["closure"] = posture.Closure({"go": ["ConductorState [ap:ST]"]})
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", program=PROG)
    assert start["created"][0]["agent"] == "quick-ds41go-flash"
    assert start["reads"] == [] and "🎛️" not in capsys.readouterr().out   # no closed-family read for a worker


def test_an_unreadable_line_with_no_earlier_reading_still_takes_the_by_room_choice(start, capsys):
    start["closure"] = posture.Closure(warning=f"{PROG}'s allocator line in force could not be read (no reply within 10s)")
    start["bands"].update(go="wall", ollama="on line", cmdcode="cold", opendesign="hot")
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41cmdcode-flash"
    assert start["how"] == [{"last_known": True}]                             # a helper binds the line as last read
    lines = [line for line in capsys.readouterr().out.splitlines() if "🎛️" in line]
    assert len(lines) == 1 and lines[0].startswith("⚠️🎛️ this helper starts on quick-ds41cmdcode-flash (cmdcode cold)")
    assert lines[0].endswith(f"; {PROG}'s allocator line in force could not be read (no reply within 10s).")


def test_a_slow_read_never_starts_a_helper_on_a_family_its_line_closes(start, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.setattr(posture, "closed_families", REAL_CLOSED)
    monkeypatch.setattr(posture, "read_ladders", posture._DEFAULT_READ_LADDERS)
    notes = {PROG: ROOT, "[ap:ST]": STATE, "[ap:UM3CSW]": LADDERS_NOTE}
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: FakeWorkflowy(notes, []))
    posture.recorded_blocks(PROG)                                             # earlier starts read both live
    posture._read_ladders_block()
    reads = []
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: Unanswered({}, reads))   # now Workflowy does not answer
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41ollama-flash"
    assert reads == [PROG, "[ap:UM3CSW]"]                                     # each read tried once, bounded
    lines = [line for line in capsys.readouterr().out.splitlines() if "🎛️" in line]
    assert len(lines) == 1
    assert lines[0].startswith(f"⚠️🎛️ {PROG}'s allocator line closes go (ConductorState [ap:ST], as last read ")
    assert "this helper starts on quick-ds41ollama-flash (ollama cold)" in lines[0]
    assert "on the helpers ladder [ap:UM3CSW] (as last read live " in lines[0]


@pytest.mark.parametrize("how", [{"parent_seat": "ses_lead"}, {"helper": True}])
def test_a_wall_pool_is_skipped_even_without_a_closed_line_or_a_program(start, capsys, how):
    start["bands"].update(go="wall", ollama="on line", cmdcode="hot", opendesign="cold")
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", **how)
    assert start["created"][0]["agent"] == "quick-ds41opendesign-flash"
    assert start["created"][0]["model"]["providerID"] == "opendesign"
    out = capsys.readouterr().out
    assert out.count("🎛️") == 1 and "opendesign cold" in out and "go wall" in out


@pytest.mark.parametrize("agent", ["quick-ds41go-flash", "quick-ds41ollama-flash",
                                  "quick-ds41cmdcode-flash", "quick-ds41opendesign-flash"])
def test_an_agent_name_alone_does_not_pin_a_subscription_pool(start, agent):
    start["bands"].update(go="hot", ollama="on line", cmdcode="cold", opendesign="hot")
    oc_seat.start_quick(agent=agent, socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41cmdcode-flash"


def test_fixed_pool_proofs_use_the_existing_explicit_model_argument(start, capsys):
    start["bands"]["go"] = "wall"
    oc_seat.start_quick(agent="quick-ds41go-flash", model="opencode-go/deepseek-v4.1-flash",
                       variant="high", socket="[ap:SOCKET]", parent_seat="ses_lead")
    created, = start["created"]
    assert created["agent"] == "quick-ds41go-flash"
    assert created["model"]["providerID"] == "opencode-go" and created["model"]["variant"] == "high"
    out = capsys.readouterr().out
    assert out.count("🎛️") == 1 and "explicit --model keeps this pool" in out


def test_program_closed_families_can_pin_the_only_open_subscription_pool(start):
    start["closure"] = posture.Closure({f: ["ConductorState [ap:ST]"] for f in ("go", "ollama", "opendesign")})
    oc_seat.start_quick(agent="quick-ds41ollama-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41cmdcode-flash"


def test_a_deliberate_model_still_moves_when_its_program_closes_that_pool(start):
    start["closure"] = posture.Closure({"go": ["ConductorState [ap:ST]"]})
    start["bands"].update(ollama="hot", cmdcode="cold", opendesign="on line")
    oc_seat.start_quick(agent="quick-ds41go-flash", model="opencode-go/deepseek-v4.1-flash",
                       socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41cmdcode-flash"


def test_an_unreadable_posture_starts_as_asked_with_one_warning(start, monkeypatch, capsys):
    monkeypatch.setattr(posture, "read_bands", lambda: (None, None, "database is locked"))
    oc_seat.start_quick(agent="quick-ds41opendesign-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41opendesign-flash"
    warnings = [line for line in capsys.readouterr().out.splitlines() if "🎛️" in line]
    assert warnings == ["⚠️🎛️ posture unreadable (database is locked): quick-ds41opendesign-flash starts as asked."]


def test_a_known_closure_still_binds_when_the_posture_is_unreadable(start, monkeypatch, capsys):
    start["closure"] = posture.Closure({"go": ["ConductorState [ap:ST]"]})
    monkeypatch.setattr(posture, "read_bands", lambda: (None, None, "database is locked"))
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41ollama-flash"
    assert capsys.readouterr().out.count("⚠️🎛️") == 1


def test_non_deepseek_requests_keep_their_deliberate_agent_and_model(start):
    oc_seat.start_quick(agent="quick-sol61-low", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-sol61-low"


def test_a_company_facing_helper_stays_on_haiku(start):
    sid = oc_seat.start_quick(agent="quick-haiku55-high", socket="[ap:SOCKET]", helper=True, program="[ap:SWSMP1]")
    assert sid.startswith("cc-") and start["created"] == []
    assert start["claude"][0]["agent"] == "quick-haiku55-high"


def test_a_company_facing_request_cannot_be_moved_into_a_chinese_pool(start):
    sid = oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", helper=True, program="[ap:SWSMP1]")
    assert sid.startswith("cc-") and start["created"] == []
    assert start["claude"][0]["agent"] == "quick-haiku55-max"


def test_a_company_facing_request_keeps_its_exclusion_when_the_line_is_unreadable(start):
    start["closure"] = posture.Closure(warning="the allocator line could not be read")
    sid = oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", helper=True, program="[ap:SWSMP1]")
    assert sid.startswith("cc-") and start["created"] == []
    assert start["claude"][0]["agent"] == "quick-haiku55-max"


@pytest.mark.parametrize("role,expected", [("helper", "ds41cmdcode-flash"), ("lead", "ds41go-flash")])
def test_helper_bases_choose_at_creation_but_lead_bases_stay_fixed(start, monkeypatch, role, expected):
    start["bands"].update(go="wall", ollama="on line", cmdcode="cold", opendesign="hot")
    seen = []
    monkeypatch.setattr(oc_seat, "read_manifest", lambda h: {})
    monkeypatch.setattr(oc_seat, "canon_manifest", lambda *a: ([], None, "", []))
    monkeypatch.setattr(oc_seat, "create_base", lambda **kw: seen.append(kw) or ("sb_test", "ses_base", True))
    args = SimpleNamespace(agent="ds41go-flash", model=None, variant=None, program=PROG,
                           role=role, manifest_ap="[ap:MANIFEST]", label=None)
    assert oc_seat.cmd_create(args) == 0
    assert seen[0]["agent"] == expected
    assert seen[0]["model"] == oc_seat.agent_model(expected)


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


# ---------------------------------------------------------------------------------------------- the worker start
# `oc.sh seat quick` without --helper or --parent-seat ([ap:9DRRZU]; the incident is [ap:DP6Z2M] item 3).

IMPLEMENTERS = {"preferred": ["sol61-xhigh"], "acceptable": ["opus55-max", "neon-xhigh", "glm54sub-max"]}
ST = ["ConductorState [ap:ST]"]


@pytest.fixture
def worker(start, monkeypatch):
    """cmd_quick's worker start through the same offline start, with an implementers ladder beside the helpers one."""
    monkeypatch.setattr(oc_seat, "seal_warning", lambda program: None)
    monkeypatch.setattr(posture, "read_ladders", lambda: ({**LADDERS, "implementers": IMPLEMENTERS}, "[ap:UM3CSW]"))

    def run(agent, *, program=PROG, model=None, row=None):
        a = SimpleNamespace(agent=agent, socket="[ap:SOCKET]", program=program, helper=False, parent_seat=None,
                            no_wait=True, title=None, model=model, variant=None, target=None, force=False, row=row,
                            line=None, map=None, no_map=True, fork_from=None, before=None, fork_self=False)
        return oc_seat.cmd_quick(a)
    return run


def launched(start) -> str:
    return (start["created"] or start["claude"])[0]["agent"]


@pytest.mark.parametrize("bands,expected", [
    ({}, "quick-ds41ollama-flash"),                                           # equal cold bands: ladder order
    ({"ollama": "hot", "cmdcode": "cold", "opendesign": "on line"}, "quick-ds41cmdcode-flash"),
])
def test_a_deepseek_worker_on_a_closed_pool_steps_down_by_room_with_one_explanation(start, worker, capsys, bands,
                                                                                    expected):
    start["closure"] = posture.Closure({"go": ST})
    start["bands"].update(bands)
    assert worker("quick-ds41go-flash") == 0
    assert launched(start) == expected
    assert start["reads"] == [PROG]                                            # one read, shared with the warning
    out = capsys.readouterr().out
    moved, = [line for line in out.splitlines() if "this worker starts on" in line]
    assert moved.startswith(f"🎛️ {PROG}'s allocator line closes go (ConductorState [ap:ST]): this worker starts on "
                            f"{expected} ({expected.split('-')[1].removeprefix('ds41')} cold): coldest open DeepSeek "
                            "pool, ladder order breaks ties on the helpers ladder [ap:UM3CSW] at 21:00 UTC, "
                            "not quick-ds41go-flash; passed over ds41go-flash (go closed)")
    assert "⚠️🎛️" not in out


def test_a_deliberate_model_on_a_closed_pool_moves_a_worker_too(start, worker):
    start["closure"] = posture.Closure({"go": ST})
    worker("quick-ds41go-flash", model="opencode-go/deepseek-v4.1-flash")
    created, = start["created"]
    assert created["agent"] == "quick-ds41ollama-flash" and created["model"]["providerID"] == "ollama-cloud"


@pytest.mark.parametrize("closed,bands,shut", [
    (("go", "ollama", "cmdcode", "opendesign"), {}, "cmdcode closed, go closed, ollama closed, opendesign closed"),
    (("go",), {"ollama": "wall", "cmdcode": "wall", "opendesign": "wall"},
     "cmdcode wall, go closed, ollama wall, opendesign wall"),
])
def test_a_deepseek_worker_with_no_open_pool_stops_and_starts_nothing(start, worker, closed, bands, shut):
    start["closure"] = posture.Closure({family: ST for family in closed})
    start["bands"].update(bands)
    with pytest.raises(SystemExit, match=re.escape(
            f"❌ {PROG}'s allocator line closes go (ConductorState [ap:ST]): no DeepSeek pool on the helpers ladder "
            f"[ap:UM3CSW] is open ({shut}): no worker seat is open, nothing started.")):
        worker("quick-ds41go-flash")
    assert start["created"] == [] and start["claude"] == []


def test_a_company_facing_deepseek_worker_on_a_closed_pool_stops(start, worker):
    start["closure"] = posture.Closure({"go": ST})
    with pytest.raises(SystemExit, match="is company-facing, so no other DeepSeek pool may be chosen"):
        worker("quick-ds41go-flash", program="[ap:SWSMP1]")
    assert start["created"] == [] and start["claude"] == []


def test_a_deepseek_worker_on_an_open_pool_starts_as_asked_and_a_band_only_warns(start, worker, capsys):
    start["closure"] = posture.Closure({"claude": ST})
    start["bands"].update(go="hot")
    worker("quick-ds41go-flash")
    assert launched(start) == "quick-ds41go-flash"
    out = capsys.readouterr().out
    assert "this worker starts on" not in out
    warning, = [line for line in out.splitlines() if line.startswith("⚠️🎛️")]
    assert "family go reads HOT on the allocator's posture" in warning and "Starting as asked" in warning


def test_the_incident_shape_a_go_worker_never_hears_quick_neon_xhigh(start, worker, capsys):
    """14:58 UTC: quick-ds41go-flash, a worker whose program's line closes go and neon, started on Go, and its warning
    named quick-neon-xhigh during Dan's Neon hold."""
    start["closure"] = posture.Closure({"go": ST, "neon": ST})
    start["bands"].update(go="wall", claude="hot", chatgpt="hot", glm="cold")
    worker("quick-ds41go-flash")
    assert launched(start) == "quick-ds41ollama-flash"
    assert "neon" not in capsys.readouterr().out


@pytest.mark.parametrize("closed,alternative", [
    (("neon",), "the next open seat on the implementers ladder [ap:UM3CSW] is glm54sub-max "
                "(--agent quick-glm54sub-max)"),
    (("neon", "glm"), "no open seat found on the implementers ladder [ap:UM3CSW] (closed for this program: glm, neon)"),
])
def test_a_hot_worker_is_never_sent_to_a_family_closed_for_its_program(start, worker, capsys, closed, alternative):
    start["closure"] = posture.Closure({family: ST for family in closed})
    start["bands"].update(claude="hot", chatgpt="hot", glm="cold")
    worker("quick-opus55-max")
    assert launched(start) == "quick-opus55-max"                               # a band only warns
    warning, = [line for line in capsys.readouterr().out.splitlines() if line.startswith("⚠️🎛️")]
    assert "family claude reads HOT on the allocator's posture" in warning and alternative in warning
    assert "neon-xhigh" not in warning


def test_a_closed_non_deepseek_worker_starts_as_asked_with_its_closure_named(start, worker, capsys):
    """Desk-213's step down the role's ladder is not built here (the Result says why): the closure is named loudly,
    with where it was read and an open seat, whatever the band."""
    start["closure"] = posture.Closure({"claude": ST, "neon": ["the allocator's look"]})
    start["bands"].update(chatgpt="hot", claude="cold", glm="cold")
    worker("quick-opus55-max")
    assert launched(start) == "quick-opus55-max" and start["reads"] == [PROG]
    out = capsys.readouterr().out
    closed, = [line for line in out.splitlines() if "is CLOSED" in line]
    assert closed.startswith("⚠️🎛️ the worker's subscription family claude is CLOSED for this program "
                             "(ConductorState [ap:ST]): the next open seat on the implementers ladder [ap:UM3CSW] is "
                             "glm54sub-max (--agent quick-glm54sub-max). Starting as asked")
    assert "neon" not in out


@pytest.mark.parametrize("agent", ["quick-ds41go-flash", "quick-opus55-max"])
def test_an_unreadable_line_warns_once_and_starts_the_worker_as_asked(start, worker, capsys, agent):
    start["closure"] = posture.Closure(warning=f"{PROG}'s allocator line in force could not be read "
                                               "(no reply within 10s)")
    worker(agent)
    assert launched(start) == agent
    warnings = [line for line in capsys.readouterr().out.splitlines() if "could not be read" in line]
    assert warnings == [f"⚠️🎛️ {PROG}'s allocator line in force could not be read (no reply within 10s): "
                        f"{agent} starts as asked."]


def test_a_worker_without_a_program_reads_no_closure(start, worker):
    worker("quick-ds41go-flash", program=None, row="IMPL.primary")
    assert launched(start) == "quick-ds41go-flash" and start["reads"] == []


def test_the_suite_switch_skips_the_worker_closure_read(start, worker, monkeypatch, capsys):
    monkeypatch.setenv("OC_SEAT_POSTURE", "off")
    start["closure"] = posture.Closure({"go": ST})
    worker("quick-ds41go-flash")
    assert launched(start) == "quick-ds41go-flash" and start["reads"] == []
    assert "🎛️" not in capsys.readouterr().out


def test_desk_226_deepseek_helper_agent_without_helper_flags_honours_closed_go(start, monkeypatch, capsys):
    """Desk-226 (DR-20261205-144, [ap:PXM89E]): `oc_seat.sh quick --agent quick-ds41go-flash --program X` with neither
    --helper nor --parent-seat still reads the program's closures and steps off closed `go` to an open DeepSeek pool."""
    monkeypatch.setattr(oc_seat, "seal_warning", lambda program: None)
    monkeypatch.setattr(oc_seat, "program_quick_maps", lambda program: [])
    monkeypatch.setattr(posture, "read_ladders", lambda: ({**LADDERS, "implementers": IMPLEMENTERS}, "[ap:UM3CSW]"))
    start["closure"] = posture.Closure({"go": ST})
    start["bands"].update(go="wall", ollama="hot", cmdcode="cold", opendesign="on line")
    rc = oc_seat.main(["quick", "--agent", "quick-ds41go-flash", "--socket", "[ap:SOCKET]",
                       "--program", PROG, "--no-wait"])
    assert rc == 0
    assert launched(start) == "quick-ds41cmdcode-flash"
    assert start["reads"] == [PROG]
    out = capsys.readouterr().out
    assert f"{PROG}'s allocator line closes go (ConductorState [ap:ST])" in out
    assert "quick-ds41cmdcode-flash (cmdcode cold)" in out


# ---------------------------------------------------------------------------------------------- role-ladder & OpenRouter
# [ap:RV65GY] (a) explicit non-DeepSeek worker step-down along its role's ladder, and (b) OpenRouter cash skip.

ROLE_BLOCK = {
    "seat_ladders": {
        "helpers": LADDERS["helpers"],
        "implementers": {
            "preferred": ["sol61-xhigh"],
            "acceptable": ["opus55-max", "neon-xhigh", "glm54sub-max", "glm53-openrouter-prime"],
        },
        "spec_authors": {
            "preferred": ["opus55-max", "opus55-xhigh"],
            "acceptable": ["sol61-max", "neon-xhigh"],
            "last_resort": ["grok47sub-xhigh"],
        },
        "deciding": {
            "preferred": ["opus55-max"],
            "acceptable": ["opus55-xhigh", "neon-xhigh"],
            "last_resort": ["grok47sub-xhigh"],
        },
        "wallclock_optimizers": {
            "preferred": ["sol61-xhigh", "opus55-xhigh"],
            "acceptable": ["sol61-max", "opus55-max"],
            "last_resort": [],
        },
    },
    "roles": {
        "implementer": "implementers",
        "quick worker": "implementers",
        "RECON": "spec_authors",
        "spec author": "spec_authors",
        "adjudicator": "deciding",
        "wall-clock optimizer": "wallclock_optimizers",
        "helper": "helpers",
    },
    "rules": {
        "cash_routes": ["ds41-flash", "glm53-openrouter-prime", "qwen3-max"],
    },
    "pools": {
        "openrouter_dollars_a_day": 0,
    },
}


@pytest.fixture
def role_worker(start, monkeypatch):
    """cmd_quick worker start with the full allocator ladders block (roles, rules, pools), Antigravity stubbed, and
    a counter proving program_title_source is called at most once."""
    import copy
    block = copy.deepcopy(ROLE_BLOCK)
    state = {"block": block, "note": "dispatch:\n  role: IMPLEMENTER\n", "socket_reads": 0, "agy": []}
    monkeypatch.setattr(oc_seat, "seal_warning", lambda program: None)
    monkeypatch.setattr(posture, "read_ladders", lambda: (state["block"], "[ap:UM3CSW]"))

    def title_source(socket):
        state["socket_reads"] += 1
        return ("[ap:SOCKET] ⚡ Task", state["note"], "")

    monkeypatch.setattr(oc_seat, "program_title_source", title_source)

    def fake_agy(**kw):
        # Exercise socket_title through the same socket_source parameter to prove zero second socket reads.
        oc_seat.socket_title(kw["socket"], kw.get("title"), agent=kw["agent"],
                             program_worker=bool(kw.get("program")) and not kw.get("helper"),
                             quick=True, facts={}, role_read=not kw.get("helper"),
                             socket_source=kw.get("socket_source"))
        state["agy"].append(kw)
        return "agy-started"

    monkeypatch.setattr(oc_seat, "start_quick_agy", fake_agy)
    start["agy"] = state["agy"]

    def run(agent, *, program=PROG, model=None, row=None):
        a = SimpleNamespace(agent=agent, socket="[ap:SOCKET]", program=program, helper=False, parent_seat=None,
                            no_wait=True, title=None, model=model, variant=None, target=None, force=False, row=row,
                            line=None, map=None, no_map=True, fork_from=None, before=None, fork_self=False)
        return oc_seat.cmd_quick(a)

    state["run"] = run
    return state


def started_agent(start) -> str:
    return (start["created"] or start["claude"] or start.get("agy") or [])[0]["agent"]


@pytest.mark.parametrize("note", ["dispatch:\n  role: IMPLEMENTER\n", "session_role: IMPLEMENTER\n"])
def test_followup_implementer_on_closed_family_steps_down_with_one_socket_read(start, role_worker, capsys, note):
    role_worker["note"] = note
    start["closure"] = posture.Closure({"claude": ST, "neon": ["the allocator's look"]})
    start["bands"].update(claude="cold", chatgpt="cold", glm="cold", neon=None)
    assert role_worker["run"]("quick-opus55-max") == 0
    # Below opus55-max on implementers: neon-xhigh (neon closed) -> glm54sub-max (glm open).
    assert started_agent(start) == "quick-glm54sub-max"
    assert start["reads"] == [PROG]
    assert role_worker["socket_reads"] == 1
    out = capsys.readouterr().out
    line, = [ln for ln in out.splitlines() if "this worker" in ln and "starts on" in ln]
    assert f"{PROG}'s allocator line closes claude (ConductorState [ap:ST])" in line
    assert "quick-glm54sub-max" in line and "implementers ladder [ap:UM3CSW]" in line
    assert "passed over neon-xhigh (neon closed)" in line


def test_followup_role_ladders_differ_recon_and_adjudicator_step_along_own_ladder(start, role_worker, capsys):
    # 1. RECON -> spec_authors (steps past opus55-xhigh to sol61-max, never implementers' sol61-xhigh or glm54sub-max).
    role_worker["note"] = "session_role: RECON\n"
    start["closure"] = posture.Closure({"claude": ST})
    start["bands"].update(claude="cold", chatgpt="cold", glm="cold", grok="cold")
    assert role_worker["run"]("quick-opus55-max") == 0
    assert started_agent(start) == "quick-sol61-max"
    assert role_worker["socket_reads"] == 1
    out = capsys.readouterr().out
    assert "spec_authors ladder [ap:UM3CSW]" in out and "opus55-xhigh (claude closed)" in out

    # 2. ADJUDICATOR -> deciding (steps to neon-xhigh, never GPT/GLM; with neon closed too, steps to grok47sub-xhigh).
    start["created"].clear()
    start["claude"].clear()
    role_worker["agy"].clear()
    role_worker["socket_reads"] = 0
    role_worker["note"] = "dispatch:\n  role: ADJUDICATOR\n"
    start["closure"] = posture.Closure({"claude": ST, "neon": ST})
    assert role_worker["run"]("quick-opus55-max", row="IMPL.primary") == 0       # socket role wins over --row
    assert started_agent(start) == "quick-grok47sub-xhigh"
    assert role_worker["socket_reads"] == 1
    out = capsys.readouterr().out
    assert "deciding ladder [ap:UM3CSW]" in out
    assert "opus55-xhigh (claude closed)" in out and "neon-xhigh (neon closed)" in out

    # 3. No socket role -> falls back to --row (ANALYST.wallclock -> wallclock_optimizers, never implementers' opus55-max or GLM).
    start["created"].clear()
    start["claude"].clear()
    role_worker["agy"].clear()
    role_worker["socket_reads"] = 0
    role_worker["note"] = "plain quick prompt with no role line\n"
    start["closure"] = posture.Closure({"chatgpt": ST})
    assert role_worker["run"]("quick-sol61-xhigh", row="ANALYST.wallclock") == 0
    assert started_agent(start) == "quick-opus55-xhigh"
    assert role_worker["socket_reads"] == 1
    assert "wallclock_optimizers ladder [ap:UM3CSW]" in capsys.readouterr().out


def test_followup_stale_cached_wallclock_ladder_skips_neon_to_open_non_neon_rung(start, role_worker, capsys):
    """Desk-399: even if a cached/stale wallclock_optimizers ladder names neon-xhigh first, posture skips Neon and
    steps to the open non-Neon rung (or refuses as no-open-rung when none is open, never seating on Neon)."""
    role_worker["note"] = "plain quick prompt with no role line\n"
    start["bands"].update(claude="cold", chatgpt="cold", glm="cold", neon=None)

    # 1. Neon named ahead of the open non-Neon rung (immediately after sol61-xhigh): skips Neon -> opus55-xhigh.
    role_worker["block"]["seat_ladders"]["wallclock_optimizers"] = {
        "preferred": ["sol61-xhigh", "neon-xhigh", "opus55-xhigh"],
        "acceptable": ["sol61-max", "opus55-max"],
        "last_resort": [],
    }
    start["closure"] = posture.Closure({"chatgpt": ST})
    assert role_worker["run"]("quick-sol61-xhigh", row="ANALYST.wallclock") == 0
    assert started_agent(start) == "quick-opus55-xhigh"
    out = capsys.readouterr().out
    assert "wallclock_optimizers ladder [ap:UM3CSW]" in out
    assert "neon-xhigh (Neon forbidden for standing or background work)" in out

    # 2. Neon named first with no sol61 rung in the cached ladder: skips Neon -> opus55-xhigh.
    start["created"].clear()
    start["claude"].clear()
    role_worker["agy"].clear()
    role_worker["block"]["seat_ladders"]["wallclock_optimizers"] = {
        "preferred": ["neon-xhigh", "opus55-xhigh"],
        "acceptable": [],
        "last_resort": [],
    }
    start["closure"] = posture.Closure({"chatgpt": ST})
    assert role_worker["run"]("quick-sol61-xhigh", row="ANALYST.wallclock") == 0
    assert started_agent(start) == "quick-opus55-xhigh"
    assert "neon-xhigh (Neon forbidden for standing or background work)" in capsys.readouterr().out

    # 3. With chatgpt and claude closed, only stale neon-xhigh remains -> waits (SystemExit no open rung, never SeatError/GLM).
    start["created"].clear()
    start["claude"].clear()
    role_worker["agy"].clear()
    start["closure"] = posture.Closure({"chatgpt": ST, "claude": ST})
    with pytest.raises(SystemExit, match=r"no rung of the wallclock_optimizers ladder \[ap:UM3CSW\] is on an open family"):
        role_worker["run"]("quick-sol61-xhigh", row="ANALYST.wallclock")
    assert start["created"] == [] and start["claude"] == [] and role_worker["agy"] == []


def test_followup_no_open_rung_on_role_ladder_refuses_in_helper_shape(start, role_worker):
    role_worker["note"] = "dispatch:\n  role: ADJUDICATOR\n"
    start["closure"] = posture.Closure({"claude": ST, "neon": ST, "grok": ST})
    start["bands"].update(chatgpt="cold", glm="cold")                            # open on implementers, NOT on deciding
    with pytest.raises(SystemExit, match=r"❌ .*closes claude \(ConductorState \[ap:ST\]\): no rung of the deciding "
                       r"ladder \[ap:UM3CSW\] is on an open family.*no worker seat is open, nothing started"):
        role_worker["run"]("quick-opus55-max")
    assert start["created"] == [] and start["claude"] == [] and role_worker["agy"] == []


def test_followup_company_facing_worker_never_steps_onto_no_chinese_family(start, role_worker, capsys):
    role_worker["note"] = "dispatch:\n  role: IMPLEMENTER\n"
    start["bands"].update(claude="cold", chatgpt="cold", glm="cold", neon=None)
    # 1. With claude, chatgpt and neon closed on Sample Swarm, only glm54sub-max (Chinese) remains -> refuses!
    start["closure"] = posture.Closure({"claude": ST, "chatgpt": ST, "neon": ST})
    with pytest.raises(SystemExit, match=r"no rung of the implementers ladder \[ap:UM3CSW\] is on an open family"):
        role_worker["run"]("quick-opus55-max", program="[ap:SWSMP1]")
    assert start["created"] == [] and start["claude"] == [] and role_worker["agy"] == []

    # 2. With claude and neon closed but chatgpt open on Sample Swarm, skips glm54sub-max (company-facing) -> sol61-xhigh.
    start["closure"] = posture.Closure({"claude": ST, "neon": ST})
    assert role_worker["run"]("quick-opus55-max", program="[ap:SWSMP1]") == 0
    assert started_agent(start) == "quick-sol61-xhigh"
    out = capsys.readouterr().out
    assert "glm54sub-max (glm company-facing)" in out


def test_followup_hot_non_closed_worker_starts_as_asked_with_warning(start, role_worker, capsys):
    role_worker["note"] = "session_role: RECON\n"
    start["closure"] = posture.Closure()
    start["bands"].update(claude="hot", chatgpt="cold")
    assert role_worker["run"]("quick-opus55-max") == 0
    assert started_agent(start) == "quick-opus55-max"
    out = capsys.readouterr().out
    assert "reads HOT on the allocator's posture" in out and "Starting as asked" in out


def test_followup_unreadable_closure_warns_and_starts_as_asked(start, role_worker, capsys):
    role_worker["note"] = "dispatch:\n  role: IMPLEMENTER\n"
    start["closure"] = posture.Closure(warning=f"{PROG}'s allocator line in force could not be read (timeout)")
    assert role_worker["run"]("quick-opus55-max") == 0
    assert started_agent(start) == "quick-opus55-max"
    assert "could not be read (timeout): quick-opus55-max starts as asked." in capsys.readouterr().out


@pytest.mark.parametrize("note,row", [
    ("session_role: MYSTERY_ROLE\n", None),
    ("plain prompt without role\n", "RESEARCH.diagnosis"),
])
def test_followup_unmapped_role_warns_and_starts_as_asked(start, role_worker, capsys, note, row):
    role_worker["note"] = note
    start["closure"] = posture.Closure({"claude": ST})
    start["bands"].update(claude="cold", chatgpt="cold")
    assert role_worker["run"]("quick-opus55-max", row=row) == 0
    assert started_agent(start) == "quick-opus55-max"
    out = capsys.readouterr().out
    assert "is CLOSED for this program" in out and "Starting as asked" in out


def test_followup_glm_worker_with_glm_closed_never_steps_onto_openrouter_unless_named(start, role_worker, capsys):
    role_worker["note"] = "dispatch:\n  role: IMPLEMENTER\n"
    start["bands"].update(claude="wall", chatgpt="wall", glm="cold", neon=None)
    start["closure"] = posture.Closure({"glm": ST, "neon": ST})
    # 1. openrouter_dollars_a_day: 0 -> glm53-openrouter-prime is NOT open -> refuses, never spends OpenRouter cash.
    with pytest.raises(SystemExit, match=r"no rung of the implementers ladder \[ap:UM3CSW\] is on an open family"):
        role_worker["run"]("quick-glm54sub-max")
    assert start["created"] == []

    # 2. Named in allocator rules.cash_routes with standing cash budget open (> 0) -> may land there.
    role_worker["block"]["pools"]["openrouter_dollars_a_day"] = 20
    assert role_worker["run"]("quick-glm54sub-max") == 0
    assert started_agent(start) == "quick-glm53-openrouter-prime"

    # 3. Standing cash 0 again, but program's line in force names glm53-openrouter-prime -> may land there.
    start["created"].clear()
    role_worker["block"]["pools"]["openrouter_dollars_a_day"] = 0
    start["closure"] = posture.Closure({"glm": ST, "neon": ST}, seats={"implementer": "glm53-openrouter-prime"})
    assert role_worker["run"]("quick-glm54sub-max") == 0
    assert started_agent(start) == "quick-glm53-openrouter-prime"


def test_followup_helper_never_steps_onto_openrouter_without_named_cash(start, monkeypatch):
    helpers_with_or = {
        "helpers": {
            "preferred": ["ds41go-flash"],
            "acceptable": ["ds41-flash"],
        },
        "rules": {"cash_routes": ["ds41-flash"]},
        "pools": {"openrouter_dollars_a_day": 0},
    }
    monkeypatch.setattr(posture, "read_ladders", lambda: (helpers_with_or, "[ap:UM3CSW]"))
    start["closure"] = posture.Closure({"go": ST})
    with pytest.raises(SystemExit, match=r"no rung of the helpers ladder \[ap:UM3CSW\] is on an open family"):
        oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"] == []

    # When the program's line names ds41-flash, the helper step-down may land there.
    start["closure"] = posture.Closure({"go": ST}, seats={"helper": "ds41-flash"})
    assert oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead") == "ses_started"
    assert start["created"][0]["agent"] == "quick-ds41-flash"


def test_background_parent_helper_skips_neon_on_helpers_ladder_while_ordinary_parent_keeps_neon(
        start, monkeypatch, capsys):
    """Desk-399 follow-up: a helpers ladder naming neon-xhigh ahead of an open non-Neon rung skips Neon for a
    background parent's helper (and for background helper rows) via background_seat_policy, while ordinary parents'
    helpers keep Neon as today."""
    helpers_with_neon = {
        "helpers": {
            "preferred": ["ds41go-flash"],
            "acceptable": ["neon-xhigh", "haiku55-max"],
        }
    }
    agy_started = []
    monkeypatch.setattr(posture, "read_ladders", lambda: (helpers_with_neon, "[ap:UM3CSW]"))
    monkeypatch.setattr(oc_seat, "start_quick_agy", lambda **kw: agy_started.append(kw) or "agy-started")
    start["bands"].update(go="wall", claude="cold", neon=None)

    # 1. Background parent in _BACKGROUND_PARENTS: skips neon-xhigh -> starts quick-haiku55-max.
    monkeypatch.setitem(oc_seat._BACKGROUND_PARENTS, "ses_bg_lead", "ANALYST.wallclock")
    start["closure"] = posture.Closure({"go": ST})
    assert oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]",
                               parent_seat="ses_bg_lead") == "cc-00000000-0000-0000-0000-000000000001"
    assert start["claude"][0]["agent"] == "quick-haiku55-max"
    assert agy_started == []
    assert "neon-xhigh (Neon forbidden for standing or background work)" in capsys.readouterr().out

    # 2. Background parent with every non-Neon rung closed (only neon-xhigh remains): refuses cleanly as no open rung.
    start["claude"].clear()
    start["closure"] = posture.Closure({"go": ST, "claude": ST})
    with pytest.raises(SystemExit, match=r"no rung of the helpers ladder \[ap:UM3CSW\] is on an open family"):
        oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_bg_lead")
    assert start["claude"] == [] and agy_started == []

    # 3. Background helper row without --parent-seat uses the same background_seat_policy rule and skips Neon.
    start["closure"] = posture.Closure({"go": ST})
    assert oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", program=PROG,
                               helper=True, row="HELPER.Analysts") == "cc-00000000-0000-0000-0000-000000000001"
    assert start["claude"][0]["agent"] == "quick-haiku55-max"
    assert agy_started == []

    # 4. Ordinary (non-background) parent on the exact same helpers ladder still lands on quick-neon-xhigh.
    start["claude"].clear()
    start["closure"] = posture.Closure({"go": ST})
    assert oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]",
                               parent_seat="ses_ordinary_lead") == "agy-started"
    assert agy_started[0]["agent"] == "quick-neon-xhigh"
    assert start["claude"] == []


@pytest.mark.parametrize("agent", ["quick-glm53-openrouter-prime", "quick-ds41-flash"])
def test_followup_explicit_openrouter_agent_starts_as_asked(start, role_worker, agent):
    start["closure"] = posture.Closure({"claude": ST})
    assert role_worker["run"](agent) == 0
    assert started_agent(start) == agent



# ---------------------------------------------------------------------------------------------- the engine's admission

class Records(Daemon):
    """test_engine_deadline's synthetic daemon (the MCP wire only: the stdlib client, run_bounded's thread and the
    keeper's PassDeadline stay real, [ap:RVDI86]) answering each node read with its note in ``notes``; a node it does
    not hold is the daemon's error."""

    def __init__(self, notes: dict):
        super().__init__()
        self.notes, self.reads = notes, []

    def reply(self, family, verb, params):
        if (family, verb) != ("node", "read"):
            return super().reply(family, verb, params)
        handle = params.get("node_handle")
        self.reads.append(handle)
        text = (f"{handle} a node\n{self.notes[handle]}" if handle in self.notes else
                json.dumps({"success": False, "error": {"code": "not_found", "message": f"{handle} is not a node"}}))
        return {"content": [{"type": "text", "text": text}]}


def conductor_state(closed) -> str:
    """A ConductorState note recording the allocator line in force: its ``closed:`` list."""
    return f"```yaml\nconductor_state:\n  version: 3\n  allocator: {{state: running, closed: {json.dumps(closed)}}}\n```\n"


@pytest.fixture
def admit(tmp_path, monkeypatch):
    """admission.read with its live closed-set read whole, against the synthetic daemon holding the program's root
    (naming ConductorState [ap:ST], which closes nothing until a test says) and no look (no state.json: the retired
    loop); the status page, bands, ladder and lines faked."""
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.setattr(admission, "_note", lambda handle: "")
    monkeypatch.setattr(oc_posture, "parse_queue", lambda note: {"entries": []})
    monkeypatch.setattr(posture, "read_bands", lambda: ({"go": "wall", "ollama": "cold"}, "21:00 UTC", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: (LADDERS, "[ap:UM3CSW]"))
    monkeypatch.setattr(admission, "_lines", lambda program, rule: (2, ["implementer"]))
    monkeypatch.setattr(admission, "_running", lambda program, roles: 0)
    monkeypatch.setattr(oc_view, "_token", lambda: "synthetic-only-no-credentials")
    daemon = Records({PROG: ROOT, "[ap:ST]": conductor_state([])})
    earlier = set(threading.enumerate())
    with serving(daemon) as url:
        monkeypatch.setattr(oc_view, "_mcp_url", lambda: url)
        monkeypatch.setattr(oc_common, "_mcp_url", lambda: url)
        try:
            yield daemon
        finally:
            # run_bounded deliberately leaves a timed-out HTTP read finishing on its daemon thread.
            # Finish this fixture's reads against THIS server before the next fixture changes _mcp_url;
            # otherwise a late retry reads the next daemon's root and state and corrupts its exact read ledger.
            daemon.mode = "ok"
            daemon.release.set()
            for thread in set(threading.enumerate()) - earlier:
                if thread.name == "workflowy-bounded":
                    thread.join(timeout=6)
                    assert not thread.is_alive(), "the fixture's bounded Workflowy read did not finish"


def commitment(*flags, agent="quick-ds41go-flash"):
    return {"program": PROG, "agent": agent, "command": [
        "quick", "--agent", agent, "--socket", "[ap:S]", "--program", PROG, *flags, "--no-wait"]}


OPEN = "0 of 2 implementer line(s) in use · ollama cold"
ON_GO = f"the allocator has go closed for {PROG} (ConductorState [ap:ST])"
DEADLINE = 2.0


def test_admission_refuses_a_worker_on_a_family_the_recorded_line_closes_with_no_look(admit, tmp_path):
    admit.notes["[ap:ST]"] = conductor_state(["go"])
    assert not (tmp_path / "state.json").exists()
    assert admission.read(commitment()) == (False, ON_GO)
    assert admit.reads == [PROG, "[ap:ST]"]                                    # the root, then its ConductorState, live


def test_admission_lets_a_worker_on_an_open_family_through(admit):
    admit.notes["[ap:ST]"] = conductor_state(["go"])
    assert admission.read(commitment(agent="quick-ds41ollama-flash")) == (True, OPEN)


@pytest.mark.parametrize("flags", [("--helper",), ("--parent-seat", "ses_lead"), ("--parent-seat=ses_lead",)])
def test_admission_steps_a_helper_commitment_down_instead(admit, flags):
    admit.notes["[ap:ST]"] = conductor_state(["go"])
    assert admission.read(commitment(*flags)) == (
        True, f"{OPEN} · the helper steps down from quick-ds41go-flash to quick-ds41ollama-flash ({ON_GO})")


def test_admission_moves_a_wall_helper_even_before_an_allocator_line_closes_it(admit):
    assert admission.read(commitment("--helper")) == (
        True, f"{OPEN} · the helper chooses by room from quick-ds41go-flash to quick-ds41ollama-flash")


def test_admission_and_the_start_share_the_coldest_pool_choice(admit, monkeypatch):
    bands = {"go": "hot", "ollama": "on line", "cmdcode": "cold", "opendesign": "wall"}
    monkeypatch.setattr(posture, "read_bands", lambda: (bands, "21:00 UTC", None))
    assert admission.read(commitment("--helper")) == (
        True, "0 of 2 implementer line(s) in use · cmdcode cold · the helper chooses by room from "
              "quick-ds41go-flash to quick-ds41cmdcode-flash")


@pytest.mark.parametrize("flags", [("--model", "opencode-go/deepseek-v4.1-flash"),
                                  ("--model=opencode-go/deepseek-v4.1-flash",)])
def test_a_fixed_pool_commitment_is_not_silently_retargeted(admit, flags):
    # Admission's pre-existing wall check still applies; --model is not an admission bypass.
    assert admission.read(commitment("--helper", *flags)) == (False, "go is at its wall (21:00 UTC)")


def test_admission_still_counts_the_allocators_look_where_one_has_run(admit, tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"programs": {PROG: {"rule": {"hard": ["opencode-go:main"]}}}}),
                                         encoding="utf-8")
    assert admission.read(commitment()) == (False, f"the allocator has go closed for {PROG} (the allocator's look)")


def test_admission_names_a_helper_commitment_with_no_open_rung(admit):
    admit.notes["[ap:ST]"] = conductor_state(sorted(set(FAMILIES.values())))
    ok, found = admission.read(commitment("--helper"))
    assert not ok and found.endswith("no rung of the helpers ladder is on an open family: no helper seat to start")


def test_a_missing_state_json_alone_is_no_failure(admit, tmp_path):
    assert not (tmp_path / "state.json").exists()                              # the retired loop: no look at all
    assert admission.read(commitment(agent="quick-ds41ollama-flash")) == (True, OPEN)
    admit.notes["[ap:ST]"] = "```yaml\nconductor_state:\n  version: 3\n```\n"   # read, and it records no line
    assert admission.read(commitment(agent="quick-ds41ollama-flash")) == (True, OPEN)


@pytest.mark.parametrize("notes,why", [
    ({PROG: "no records here"}, f"{PROG}'s root names no quick_state and no ConductorState"),
    ({PROG: ROOT, "[ap:ST]": "no state here"}, "its ConductorState [ap:ST] does not parse"),
    ({PROG: ROOT}, "[ap:ST] is not a node"),
])
@pytest.mark.parametrize("agent,flags", [("quick-ds41ollama-flash", ()), ("quick-ds41go-flash", ("--helper",))])
def test_an_unreadable_recorded_line_fails_the_commitment_named_never_closed_to_nothing(admit, notes, why, agent, flags):
    """Read as closed to nothing, the open worker would pass and the helper would start as asked: each fails instead."""
    admit.notes.clear()
    admit.notes.update(notes)
    ok, found = admission.read(commitment(*flags, agent=agent))
    assert not ok and found.startswith(f"{PROG}'s allocator line in force could not be read (") and why in found


def test_inside_a_keeper_pass_a_recorded_line_workflowy_does_not_answer_decides_nothing(admit, monkeypatch):
    """checks.run's contract: a read that met the pass's deadline decides nothing (the commitment is matched again next
    pass, never failed on it). The line is read under the pass's own deadline, never cut at recorded_blocks' bound,
    held below it here as 10 s is below the keeper's 25 s; outside a pass the same silence is doubt: it fails, named."""
    monkeypatch.setattr(posture, "CLOSED_READ_S", 1.0)
    admit.notes["[ap:ST]"] = conductor_state(["go"])
    ctx = checks.Ctx(None, None, 0.0, commitment=commitment())
    with I.pass_deadline(I.PassDeadline(DEADLINE)):                            # answered: the refusal is a decision
        assert checks.run(["admission"], ctx) == ("admission", checks.Check(False, ON_GO))
    admit.mode = "hang"                                                       # Workflowy stops answering
    reach = I.PassDeadline(DEADLINE)
    with I.pass_deadline(reach):
        with pytest.raises(I.WorkflowyUnreachable, match="the check admission could not reach Workflowy"):
            checks.run(["admission"], ctx)
    assert reach.first == f"no answer to node read within {DEADLINE:g} s"
    assert checks.run(["admission"], ctx) == ("admission", checks.Check(
        False, f"{PROG}'s allocator line in force could not be read (no reply within 1s)"))


NOTE, LINES, BOUND = admission._note, admission._lines, admission.READ_SECONDS   # the real ones, before admit fakes them


@pytest.fixture
def pages(admit, monkeypatch):
    """admit with admission's own note reader real (the status page, the program's policy: its client and run_bounded's
    thread, against the synthetic daemon, which now holds the status page) and READ_SECONDS held below the pass's
    deadline, as 20 s is below the keeper's 25 s."""
    monkeypatch.setattr(admission, "_note", NOTE)
    monkeypatch.setattr(admission, "READ_SECONDS", 1.0)
    admit.notes[oc_posture.QUEUE_PAGE] = "the allocator's status page"
    return admit


def test_inside_a_keeper_pass_a_status_page_workflowy_does_not_answer_decides_nothing(pages):
    """The status page, the first read, is read under the pass's own deadline, never cut at READ_SECONDS: a Workflowy
    that does not answer it is the pass's miss (the commitment is matched again next pass, never failed on it). Outside
    a pass READ_SECONDS, still 20 s, bounds the same read: the silence is doubt, and fails, named."""
    assert BOUND == 20.0
    ctx = checks.Ctx(None, None, 0.0, commitment=commitment(agent="quick-ds41ollama-flash"))
    with I.pass_deadline(I.PassDeadline(DEADLINE)):                            # answered: the commitment is decided
        assert checks.run(["admission"], ctx) == (None, checks.Check(True, OPEN))
    assert pages.reads == [oc_posture.QUEUE_PAGE, PROG, "[ap:ST]"]             # the status page first, live
    pages.mode = "hang"                                                       # Workflowy stops answering
    reach = I.PassDeadline(DEADLINE)
    with I.pass_deadline(reach):
        began = time.monotonic()
        with pytest.raises(I.WorkflowyUnreachable, match="the check admission could not reach Workflowy"):
            checks.run(["admission"], ctx)
        took = time.monotonic() - began
    assert took >= DEADLINE                                                   # never cut at READ_SECONDS
    assert (reach.first, reach.misses) == (f"no answer to node read within {DEADLINE:g} s", 1)   # the status page's
    assert checks.run(["admission"], ctx) == ("admission", checks.Check(
        False, "the allocator's status page could not be read (no reply within 1s)"))


def test_inside_a_keeper_pass_the_policy_read_waits_for_the_pass_too(pages):
    """The program's policy (its lines, where no look decided them) is read by the same reader: inside a pass under the
    pass's own deadline, its miss; outside one under READ_SECONDS."""
    pages.notes[PROG] = ROOT + "```yaml\npolicy:\n  hold_lines: 3\n```\n"
    with I.pass_deadline(I.PassDeadline(DEADLINE)):                            # answered: its policy's lines
        assert LINES(PROG, {}) == (3, [])
    pages.mode = "hang"
    reach = I.PassDeadline(DEADLINE)
    with I.pass_deadline(reach):
        with pytest.raises(I.WorkflowyUnreachable, match=f"no answer to node read within {DEADLINE:g} s"):
            LINES(PROG, {})
    assert reach.first == f"no answer to node read within {DEADLINE:g} s"
    with pytest.raises(TimeoutError, match="no reply within 1s"):
        LINES(PROG, {})
