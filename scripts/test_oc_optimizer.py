"""oc.sh optimizer digest: the critical path, transitions, repetition and the rendered page, over synthetic sessions."""
import oc_optimizer as O

MIN = 60_000


def step(start_min, end_min):
    return {"start": start_min * MIN, "end": end_min * MIN, "wall_ms": (end_min - start_min) * MIN}


def session(sid, role, spans, calls=None, side=None):
    return {"sid": sid, "role": role, "title": f"{sid} title", "wall_ms": 0, "active_ms": 0, "steps": len(spans),
            "step_details": [step(a, b) for a, b in spans], "step_calls": calls or [[] for _ in spans],
            "test_side": side or {}}


def test_primary_idle_gaps_name_what_else_ran():
    sessions = [session("w1", "UNKNOWN", [(0, 30), (31, 60)]),
                session("w2", "IMPLEMENTER", [(200, 260)]),
                session("c", "CONDUCTOR", [(70, 80), (150, 155)]),
                session("h", "UNKNOWN", [(100, 120)])]          # a helper: it has a parent, so never a primary
    path = O.critical_path(sessions, {"h": "w1"}, 0, 300 * MIN)
    assert path["primary_sessions"] == ["w1", "w2"]
    assert [(g["start"] // MIN, g["end"] // MIN) for g in path["gaps"]] == [(60, 200), (260, 300)]
    assert path["idle_ms"] == 180 * MIN and path["primary_busy_ms"] == 119 * MIN
    assert path["gaps"][0]["others"] == {"UNKNOWN": 20 * MIN, "CONDUCTOR": 15 * MIN}
    assert path["gaps"][1]["others"] == {}


def test_short_gaps_are_turn_taking_not_idle():
    path = O.critical_path([session("w", "UNKNOWN", [(0, 10), (15, 30)])], {}, None, None)
    assert path["gaps"] == [] and path["elapsed_ms"] == 30 * MIN


def test_transitions_between_primary_workers_only():
    sessions = [session("w1", "UNKNOWN", [(0, 50)]), session("a", "PROMPT AUTHOR", [(55, 70)]),
                session("w2", "UNKNOWN", [(80, 120)])]
    assert [(t["from"], t["to"], t["ms"] // MIN) for t in O.transitions(sessions, {})] == [("w1", "w2", 30)]


def test_repetition_counts_sessions_and_normalizes_commands():
    read = {"tool": "read", "path": "/repo/static/m.js"}
    wf = {"tool": "wf.node", "verb": "read", "h": {"node_handle": "[ap:M3HAJR]"}}
    setup = lambda n: {"tool": "bash", "cmd": f"cd /repo && python3 tests/run_browser_checks.py --suite s{n}",
                       "test_work": "pure"}
    sessions = [session(f"s{i}", "UNKNOWN", [(i, i + 1)], [[read, wf, setup(i), {"tool": "bash", "cmd": "git status"}]])
                for i in range(3)]
    rep = O.repetition(sessions)
    assert {"what": "file /repo/static/m.js", "sessions": 3, "count": 3} in rep["reads"]
    assert {"what": "workflowy [ap:M3HAJR]", "sessions": 3, "count": 3} in rep["reads"]
    assert rep["commands"] == [{"what": "cd /repo && pythonN tests/run_browser_checks.py --suite sN", "sessions": 3,
                                "count": 3, "tests": True}]   # git status is skipped as a probe


def test_digest_renders_its_sections():
    sessions = [session("w1", "UNKNOWN", [(0, 30)], side={"test_ms": 20 * MIN, "test_steps": 4}),
                session("w2", "UNKNOWN", [(100, 130)])]
    res = {"sessions": sessions, "total": {"test_side": {"test_ms": 20 * MIN}, "tool_execution": {"tests": 0}}}
    d = O.build_digest(res, "[ap:ROOTAA]", 0, 130 * MIN, {}, "lines 1")
    assert d["schema"] == "wallclock-digest/1" and d["primary_test_side"]["test_ms"] == 20 * MIN
    text = O.render(d)
    for heading in ("## The critical path", "## Transitions between primary workers", "## Test and fixture work",
                    "## Sessions (primary first)", "## Read by 3 or more sessions", "## Commands run again",
                    "## Program Core now"):
        assert heading in text
    assert "primary idle (gaps ≥ 10 min): 70.0 min" in text and "test-side 20.0 min" in text


def test_digest_cli_writes_its_folder(tmp_path, monkeypatch):
    class Inv:
        pass
    import oc_telemetry as T
    monkeypatch.setattr(T, "Inventory", Inv)
    monkeypatch.setattr(T, "phase_program_targets", lambda inv, prog: [{"sid": "w1", "parent": None}])
    seen = {}

    def fake_run(inv, targets, use_cache, since, until, calls=False):
        seen.update(calls=calls, since=since, until=until)
        return {"sessions": [session("w1", "UNKNOWN", [(0, 30)])], "total": {}}
    monkeypatch.setattr(T, "phase_run", fake_run)
    monkeypatch.setattr(O, "_meta_now", lambda program: "now")
    assert O.main(["digest", "ROOTAA", "--since", "2026-12-03T16:45:00Z", "--out", str(tmp_path)]) == 0
    assert seen["calls"] is True and seen["since"] == T.iso_to_ms("2026-12-03T16:45:00Z")
    assert (tmp_path / "digest.md").read_text().startswith("# Wall-clock digest · [ap:ROOTAA]")
    assert (tmp_path / "digest.json").exists()


# ------------------------------------------------------------------------------ start · done · skip · status

import json
import pytest

HOUR = 3600
NOW = 1_800_000_000.0
FAMILIES = {"openai": "chatgpt", "anthropic": "claude"}


@pytest.fixture
def agents(tmp_path):
    folder = tmp_path / "agents"
    folder.mkdir()
    for name, model in (("quick-sol61-xhigh", "openai/gpt-6.1-sol#xhigh"), ("quick-opus55-xhigh", "anthropic/claude-opus-5-5#xhigh"),
                        ("quick-sol61-max", "openai/gpt-6.1-sol#max"), ("quick-opus55-max", "anthropic/claude-opus-5-5#max")):
        (folder / f"{name}.md").write_text(f"---\nmodel: {model}\n---\n", encoding="utf-8")
    return folder


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(O, "PROGRAMS", tmp_path / "programs")
    monkeypatch.setattr(O, "FLEET_DIR", tmp_path / "fleet")
    monkeypatch.setattr(O, "_now", lambda: NOW)
    return tmp_path


LADDERS = {"wallclock_optimizers": {"preferred": ["sol61-xhigh", "opus55-xhigh"], "acceptable": ["sol61-max", "opus55-max"],
                                    "last_resort": []}}


def test_seat_by_room_sol_on_a_tie(agents):
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["tier"] == "preferred" and passed == ["opus55-xhigh (claude cold)"]
    pick, _ = O.choose_seat(LADDERS, {"chatgpt": "hot", "claude": "on line"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


def test_seat_skips_closed_and_wall_and_refuses_below_frontier(agents):
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, {"chatgpt"}, FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"
    assert "sol61-xhigh (chatgpt closed by the program's allocator line)" in passed
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "wall", "claude": "cold"}, {"claude"}, FAMILIES, agents=agents)
    assert pick is None and len(passed) == 4 and "sol61-max (chatgpt at its wall)" in passed
    # a posture that cannot be read: every band unknown, the ladder order decides
    pick, _ = O.choose_seat(LADDERS, None, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["band"] == "unknown"


def test_seat_uses_the_default_ladder_when_the_page_has_none(agents):
    assert O.ladder_rungs({"helpers": {}})[1] is False
    pick, _ = O.choose_seat({"helpers": {}}, {"chatgpt": "hot", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


def facts(passes=(), first=NOW - 3 * HOUR, status="running"):
    return {"status": status, "first_started": first, "passes": list(passes)}


def test_first_pass_due_two_hours_in():
    t = O.pass_timing({}, facts(first=NOW - 1 * HOUR), NOW)
    assert t["state"] == "later" and t["due_at"] == NOW + HOUR and t["last"] is None
    assert O.pass_timing({}, facts(first=NOW - 3 * HOUR), NOW)["state"] == "due"


def test_running_pass_wins_and_done_sets_the_next():
    running = {"sid": "cc-a", "started": NOW - 600, "state": "busy", "at": NOW - 60}
    assert O.pass_timing({}, facts([running]), NOW)["state"] == "running"
    st = {"last_start": {"at": NOW - 2 * HOUR, "session": "cc-a"},
          "last_done": {"at": NOW - HOUR, "next": NOW + 2 * HOUR, "hot_list": "[ap:HOTHOT]"}}
    t = O.pass_timing(st, facts([{**running, "state": "idle"}]), NOW)
    assert t["state"] == "later" and t["due_at"] == NOW + 2 * HOUR and t["last"]["hot_list"] == "[ap:HOTHOT]"
    st["last_done"] = {"at": NOW - HOUR, "none": True, "why": "nothing left"}
    assert O.pass_timing(st, facts(), NOW)["state"] == "none"


def test_pass_without_done_falls_back_to_program_core():
    ended = {"sid": "cc-dead", "started": NOW - 5 * HOUR, "state": "ended", "at": NOW - 4 * HOUR}
    t = O.pass_timing({}, facts([ended]), NOW)       # no state file at all
    assert t["last"]["source"] == "program core" and t["due_at"] == NOW - 2 * HOUR and t["state"] == "due"


def test_skip_until_a_time_and_until_done():
    st = {"skip": {"at": NOW, "until": NOW + HOUR, "until_done": False, "why": "short program"}}
    assert O.pass_timing(st, facts(), NOW)["state"] == "skipped"
    assert O.pass_timing(st, facts(), NOW + 2 * HOUR)["state"] == "due"
    st = {"skip": {"at": NOW, "until": None, "until_done": True, "why": "short"}}
    assert O.pass_timing(st, facts(), NOW)["state"] == "skipped"
    assert O.pass_timing(st, facts(status="done"), NOW)["state"] == "due"


def test_done_skip_status_round_trip(state, monkeypatch, capsys):
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True: facts())
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 0
    st = json.loads((state / "programs" / "ROOTAA.json").read_text())
    assert st["last_done"]["next"] == NOW + 3 * HOUR and st["last_done"]["hot_list"] == "[ap:HOTHOT]"
    why = state / "why.txt"
    why.write_text("a 40-minute program\n")
    assert O.main(["skip", "ROOTAA", "--until", "4h", "--why-file", str(why)]) == 0
    capsys.readouterr()
    assert O.main(["status", "ROOTAA", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["programs"][0]
    assert row["timing"]["state"] == "skipped" and row["skip"]["why"] == "a 40-minute program"
    assert O.main(["skip", "ROOTAA", "--clear"]) == 0
    capsys.readouterr()
    assert O.main(["status", "ROOTAA"]) == 0
    out = capsys.readouterr().out
    assert "next due 2027-01-15T11:00Z (in 3h 00m)" in out and "hot list [ap:HOTHOT]" in out and "Fleet once-over: none yet" in out


def test_done_and_skip_refuse_bad_input(state, capsys):
    assert O.main(["done", "ROOTAA", "--hot-list", "[ap:HOTHOT]", "--next", "30m"]) == 2
    assert O.main(["done", "ROOTAA", "--hot-list", "[ap:HOTHOT]", "--next", "none"]) == 2
    assert O.main(["done", "ROOTAA", "--hot-list", "hot list", "--next", "3h"]) == 2
    why = state / "why.txt"
    why.write_text("because")
    assert O.main(["skip", "ROOTAA", "--until", "2020-01-01T00:00Z", "--why-file", str(why)]) == 2
    assert O.main(["skip", "ROOTAA", "--until", "4h"]) == 2
    assert not (state / "programs" / "ROOTAA.json").exists()


RECORDS = {"name": "[ap:ROOTAA] ⚡ QUICK PROGRAM · The composer", "quick": True, "policy": {"job": "[ap:JOBJOB]"},
           "plan": "[ap:JOBJOB]", "working": None, "hot_list": None, "maps": ["[ap:K8FSEV]"], "stage": None,
           "tests": {}}


@pytest.fixture
def start_env(state, agents, monkeypatch):
    import oc_seat_posture as P
    seen = {}
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True: facts())
    monkeypatch.setattr(O, "program_records", lambda p: dict(RECORDS))
    monkeypatch.setattr(O, "allocator_line", lambda p: ([("[ap:ROOTAA] quick_state", {"last_line": "lines 2 · closed: go"})], None))
    monkeypatch.setattr(P, "look_closed", lambda p: set())
    monkeypatch.setattr(P, "read_ladders", lambda: (LADDERS, "[ap:UM3CSW]"))
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "hot", "claude": "cold"}, "22:00 UTC", None))
    monkeypatch.setattr(P, "call_families", lambda: dict(FAMILIES))
    monkeypatch.setattr(P, "AGENTS", agents)

    def fake_digest(program, since=None, until=None, out=None, use_cache=True):
        seen["digest_since"] = since
        return state / "d" / "digest.md", {"window": {"since": int((NOW - 3 * HOUR) * 1000)}}
    monkeypatch.setattr(O, "digest", fake_digest)

    def fake_socket(parent, name, content):
        seen.update(parent=parent, name=name, content=content)
        return "[ap:SOCKET]"
    monkeypatch.setattr(O, "write_socket", fake_socket)

    def fake_seat(agent, socket, program):
        seen.update(agent=agent, socket=socket, program=program)
        return "cc-12345678-1234-1234-1234-123456789abc", "🚀 …", 0
    monkeypatch.setattr(O, "start_seat", fake_seat)
    return seen


def test_start_writes_socket_prompt_and_state(start_env, state, capsys):
    note = state / "note.txt"
    note.write_text("U05 lands next; the fixture rewrite looks slow\n")
    assert O.main(["start", "ROOTAA", "--note-file", str(note)]) == 0
    out = capsys.readouterr().out
    assert start_env["agent"] == "quick-opus55-xhigh" and start_env["parent"] == "[ap:ROOTAA]"
    assert start_env["name"] == "⚡ QUICK · WALL-CLOCK OPTIMIZER · since 05:00 UTC · quick-opus55-xhigh"
    prompt = start_env["content"]
    assert prompt.startswith("session_role: WALLCLOCK_OPTIMIZER\n") and "[ap:3XGMY1]" in prompt
    for line in ("Program: [ap:ROOTAA] · quick · The composer", f"Digest: {state / 'd' / 'digest.md'} (JSON beside it).",
                 "Hot list: none yet (create `🏎️ Wall-clock hot list` beneath the root [ap:ROOTAA])",
                 "Previous pass: none", "Plan: the job [ap:JOBJOB]", "[ap:K8FSEV]",
                 "Allocator line: lines 2 · closed: go (from [ap:ROOTAA] quick_state) · closed: go",
                 "From the Conductor: U05 lands next; the fixture rewrite looks slow",
                 'End with: oc.sh optimizer done "[ap:ROOTAA]" --hot-list "[ap:H]" --next ‹duration|none›'):
        assert line in prompt, line
    assert start_env["digest_since"] is None                       # the first pass: from the first worker
    st = json.loads((state / "programs" / "ROOTAA.json").read_text())
    assert st["last_start"]["session"].startswith("cc-12345678") and st["last_start"]["socket"] == "[ap:SOCKET]"
    assert "oc_seat.sh wait cc-12345678-1234-1234-1234-123456789abc --max 3000" in out


def test_start_dry_run_writes_nothing(start_env, state, capsys):
    assert O.main(["start", "ROOTAA", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry run: nothing written" in out and "--row ANALYST.wallclock --no-wait" in out
    assert "content" not in start_env and "agent" not in start_env and not (state / "programs").exists()


def test_start_refuses_while_a_pass_runs_and_when_no_rung_is_open(start_env, monkeypatch, capsys):
    import oc_seat_posture as P
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True: facts([{"sid": "cc-run", "started": NOW, "state": "busy"}]))
    assert O.main(["start", "ROOTAA"]) == 2 and "cc-run" in capsys.readouterr().out
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True: facts())
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "wall", "claude": "wall"}, "22:00 UTC", None))
    assert O.main(["start", "ROOTAA"]) == 3 and "content" not in start_env


def test_full_program_socket_beneath_working_notes_with_an_older_hot_list(start_env, monkeypatch):
    monkeypatch.setattr(O, "program_records", lambda p: {**RECORDS, "quick": False, "plan": "[ap:STATES]",
                                                         "working": {"uuid": "abcdef12-0000-0000-0000-000000000000"},
                                                         "hot_list": {"handle": "[ap:OLDHOT]", "older": True},
                                                         "tests": {"protocol": "[ap:4O9R23]", "cadence": "conductor"}})
    assert O.main(["start", "ROOTAA", "--agent", "sol61-max"]) == 0
    assert start_env["parent"].startswith("abcdef12") and start_env["agent"] == "quick-sol61-max"
    prompt = start_env["content"]
    assert "Hot list: [ap:OLDHOT] (an older 🔥 Test hot list: rename it" in prompt and "Plan: ConductorState [ap:STATES]" in prompt
    assert "Tests: protocol [ap:4O9R23] · cadence conductor" in prompt and '--hot-list "[ap:OLDHOT]"' in prompt


def test_start_seat_reads_the_session_from_the_launch_line(monkeypatch):
    class Done:
        returncode = 0
        stdout = ("🎛️ posture 22:00 UTC · worker claude cold\n"
                  "🚀 QUICK WORKER cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee · quick-opus55-xhigh (…) · socket [ap:SOCKET]\n"
                  "🛎️ wait cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n")
        stderr = ""
    seen = {}
    monkeypatch.setattr(O.subprocess, "run", lambda cmd, **kw: seen.setdefault("cmd", cmd) and Done())
    sid, _out, code = O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", "[ap:ROOTAA]")
    assert sid == "cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee" and code == 0
    assert seen["cmd"][2:] == ["quick", "--agent", "quick-opus55-xhigh", "--socket", "[ap:SOCKET]", "--program",
                               "[ap:ROOTAA]", "--row", "ANALYST.wallclock", "--no-wait"]


def test_the_optimizers_own_passes_are_support_in_the_digest():
    assert O.is_pass_session({"title": "▸ ⚡ quick worker · [ap:SOCKET] · WALLCLOCK OPTIMIZER · since"})
    assert O.is_pass_session({"title": "x"}, {"record": {"labels": {"stamp_v": 1, "row": "ANALYST.wallclock"}}})
    assert not O.is_pass_session({"title": "▸ ⚡ quick worker · [ap:SOCKET] · IMPLEMENTER"})
    s = session("p", "WALL-CLOCK OPTIMIZER", [(0, 30)])
    assert O.critical_path([s], {}, 0, 60 * MIN)["primary_sessions"] == []
