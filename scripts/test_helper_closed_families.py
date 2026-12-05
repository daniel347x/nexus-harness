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

    def closed(program):
        seen["reads"].append(program)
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


def test_an_unreadable_line_starts_the_helper_as_asked_with_one_warning(start, capsys):
    start["closure"] = posture.Closure(warning=f"{PROG}'s allocator line in force could not be read (no reply within 10s)")
    oc_seat.start_quick(agent="quick-ds41go-flash", socket="[ap:SOCKET]", parent_seat="ses_lead")
    assert start["created"][0]["agent"] == "quick-ds41go-flash"
    warnings = [line for line in capsys.readouterr().out.splitlines() if "⚠️🎛️" in line]
    assert warnings == [f"⚠️🎛️ {PROG}'s allocator line in force could not be read (no reply within 10s): "
                        "quick-ds41go-flash starts as asked."]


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
