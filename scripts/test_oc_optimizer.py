"""Kept oc_optimizer.py unit tests: recorded-facts digest, seat choice, prompt wording, start_seat, install."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_optimizer as O
from engine.alloc.schema import ensure as ensure_alloc
from engine.optimizer.schema import ensure as ensure_optimizer
from engine.state.schema import ensure as ensure_state
from engine.store import Store

MIN = 60_000
NOW = 1_800_000_000.0
HOUR = 3600.0
P = "[ap:ROOTAA]"
NOTES_AP = "[ap:WORK01]"

LADDERS = {
    "wallclock_optimizers": {
        "preferred": ["sol61-xhigh", "opus55-xhigh"],
        "acceptable": ["sol61-max", "opus55-max"],
        "last_resort": ["neon-xhigh"],
    },
}
FAMILIES = {"openai": "chatgpt", "anthropic": "claude", "antigravity": "neon"}


def step(start_min: int, end_min: int) -> dict:
    return {"start": start_min * MIN, "end": end_min * MIN, "wall_ms": (end_min - start_min) * MIN}


def session(
    sid: str,
    role: str | None,
    spans: list[tuple[int, int]],
    calls=None,
    side=None,
    row: str | None = None,
    backend: str | None = None,
    purpose: str | None = None,
) -> dict:
    return {
        "sid": sid,
        "role": role,
        "title": f"{sid} title",
        "wall_ms": 0,
        "active_ms": 0,
        "steps": len(spans),
        "step_details": [step(a, b) for a, b in spans],
        "step_calls": calls or [[] for _ in spans],
        "test_side": side or {},
        "row": row,
        "backend": backend,
        **({"assignment_purpose": purpose} if purpose else {}),
    }


def worker(sid: str, spans: list[tuple[int, int]], **over) -> dict:
    return session(sid, "UNKNOWN", spans, row="IMPL.primary", **over)


# ------------------------------------------------------------------------------ digest (recorded facts only)


def test_primary_idle_gaps_name_what_else_ran():
    sessions = [
        worker("w1", [(0, 30), (31, 60)]),
        session("w2", "IMPLEMENTER", [(200, 260)]),
        session("c", "CONDUCTOR", [(70, 80), (150, 155)]),
        session("h", "UNKNOWN", [(100, 120)]),
    ]
    path = O.critical_path(sessions, {"h": "w1"}, 0, 300 * MIN)
    assert path["primary_sessions"] == ["w1", "w2"]
    assert [(g["start"] // MIN, g["end"] // MIN) for g in path["gaps"]] == [(60, 200), (260, 300)]
    assert path["idle_ms"] == 180 * MIN and path["primary_busy_ms"] == 119 * MIN
    assert path["gaps"][0]["others"] == {"not known": 20 * MIN, "CONDUCTOR": 15 * MIN}
    assert path["gaps"][1]["others"] == {}


def test_short_gaps_are_turn_taking_not_idle():
    path = O.critical_path([worker("w", [(0, 10), (15, 30)])], {}, None, None)
    assert path["gaps"] == [] and path["elapsed_ms"] == 30 * MIN


def test_transitions_between_primary_workers_only():
    sessions = [worker("w1", [(0, 50)]), session("a", "PROMPT AUTHOR", [(55, 70)]), worker("w2", [(80, 120)])]
    assert [(t["from"], t["to"], t["ms"] // MIN) for t in O.transitions(sessions, {})] == [("w1", "w2", 30)]


def test_transitions_hand_over_from_the_line_that_finished_last_never_across_a_running_line():
    sessions = [
        worker("a3", [(0, 50)]),
        worker("b", [(5, 89)]),
        worker("a4", [(90, 123)]),
        worker("a5", [(328, 342)]),
    ]
    assert [(t["from"], t["to"], t["ms"] // MIN) for t in O.transitions(sessions, {})] == [
        ("b", "a4", 1),
        ("a4", "a5", 205),
    ]


def test_digest_classification_reads_recorded_facts_only_and_counts_unrecorded_as_not_known():
    cases = {
        "helper": (worker("h", [(0, 1)]), "w1", "support"),
        "typed implementation": (session("i1", "UNKNOWN", [(0, 1)], purpose="implementation"), None, "primary"),
        "typed support": (session("s1", "IMPLEMENTER", [(0, 1)], row="IMPL.repair", purpose="support"), None, "support"),
        "row IMPL.primary": (worker("p1", [(0, 1)]), None, "primary"),
        "row RESEARCH.explain": (session("r1", "UNKNOWN", [(0, 1)], row="RESEARCH.explain"), None, "support"),
        "row ANALYST.wallclock": (session("o1", "UNKNOWN", [(0, 1)], row=O.ROW), None, "support"),
        "role IMPLEMENTER": (session("p2", "IMPLEMENTER", [(0, 1)]), None, "primary"),
        "role CONDUCTOR": (session("c1", "CONDUCTOR", [(0, 1)]), None, "support"),
        "no recorded facts": (session("u1", "UNKNOWN", [(0, 1)]), None, "not known"),
    }
    got = {name: O.classify_session(s, parent)[0] for name, (s, parent, _want) in cases.items()}
    assert got == {name: want for name, (_s, _p, want) in cases.items()}

    # Optimizer pass detection uses recorded row only, never titles.
    assert O.is_pass_session({"row": O.ROW})
    assert O.is_pass_session({"row": O.TOWER_ROW})
    assert O.is_pass_session({"row": O.VETO_ROW})
    assert not O.is_pass_session({"title": "WALLCLOCK OPTIMIZER"})


def test_repetition_counts_sessions_and_normalizes_commands():
    read = {"tool": "read", "path": "/repo/static/m.js"}
    wf = {"tool": "wf.node", "verb": "read", "h": {"node_handle": "[ap:M3HAJR]"}}
    setup = lambda n: {"tool": "bash", "cmd": f"cd /repo && python3 tests/run_browser_checks.py --suite s{n}", "test_work": "pure"}
    sessions = [
        session(f"s{i}", "UNKNOWN", [(i, i + 1)], [[read, wf, setup(i), {"tool": "bash", "cmd": "git status"}]])
        for i in range(3)
    ]
    rep = O.repetition(sessions)
    assert {"what": "file /repo/static/m.js", "sessions": 3, "count": 3} in rep["reads"]
    assert {"what": "workflowy [ap:M3HAJR]", "sessions": 3, "count": 3} in rep["reads"]
    assert rep["commands"] == [{
        "what": "cd /repo && pythonN tests/run_browser_checks.py --suite sN",
        "sessions": 3,
        "count": 3,
        "tests": True,
    }]


def test_digest_renders_its_sections():
    sessions = [
        worker("w1", [(0, 30)], side={"test_ms": 20 * MIN, "test_steps": 4}),
        worker("w2", [(100, 130)]),
        session("u1", "UNKNOWN", [(50, 60)]),
    ]
    res = {"sessions": sessions, "total": {"test_side": {"test_ms": 20 * MIN}, "tool_execution": {"tests": 0}}}
    d = O.build_digest(res, P, 0, 130 * MIN, {}, "open_sessions: 2")
    assert d["schema"] == "wallclock-digest/1"
    assert d["primary_test_side"]["test_ms"] == 20 * MIN
    assert d["critical_path"]["not_known_sessions"] == ["u1"]
    text = O.render(d)
    for heading in (
        "## The critical path",
        "## Transitions between primary workers",
        "## Test and fixture work",
        "## Sessions (primary first)",
        "## Read by 3 or more sessions",
        "## Commands run again",
        "## Program Core now",
    ):
        assert heading in text
    assert "primary idle (gaps ≥ 10 min): 70.0 min" in text
    assert "not known: 1" in text
    assert "test-side 20.0 min" in text
    assert O.PRIMARY_RULE in text
    assert "| w1 | UNKNOWN · IMPL.primary | yes · row IMPL.primary |" in text


def test_digest_cli_writes_its_folder(tmp_path: Path, monkeypatch):
    seen: dict = {}

    def fake_run(program, since, until, use_cache):
        seen.update(program=program, since=since, until=until, use_cache=use_cache)
        return (
            {"w1": None},
            {"sessions": [session("w1", "UNKNOWN", [(0, 30)], row="IMPL.primary")], "total": {}},
        )

    monkeypatch.setattr(O, "_telemetry_phase_run", fake_run)
    monkeypatch.setattr(O, "_meta_now", lambda program, **kw: "now")
    assert O.main(["digest", "ROOTAA", "--since", "2026-12-03T16:45:00Z", "--out", str(tmp_path)]) == 0
    assert seen["program"] == P and seen["since"] == O._iso_to_ms("2026-12-03T16:45:00Z") and seen["use_cache"] is True
    assert (tmp_path / "digest.md").read_text(encoding="utf-8").startswith("# Wall-clock digest · [ap:ROOTAA]")
    assert (tmp_path / "digest.json").exists()


# ------------------------------------------------------------------------------ seat choice & start_seat


@pytest.fixture
def agents(tmp_path: Path) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    for name, model in (
        ("quick-sol61-xhigh", "openai/gpt-6.1#xhigh"),
        ("quick-sol61-max", "openai/gpt-6.1#max"),
        ("quick-opus55-xhigh", "anthropic/claude-opus-5-5#xhigh"),
        ("quick-opus55-max", "anthropic/claude-opus-5-5#max"),
        ("quick-neon-xhigh", "antigravity/gemini-4-neon#xhigh"),
    ):
        (d / f"{name}.md").write_text(f"---\nmodel: {model}\n---\n", encoding="utf-8")
    return d


def test_seat_by_room_sol_on_a_tie(agents: Path):
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["tier"] == "preferred"
    assert passed == ["opus55-xhigh (claude cold)"]
    pick, _ = O.choose_seat(LADDERS, {"chatgpt": "hot", "claude": "on line"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


def test_seat_skips_closed_and_wall_and_neon_gate(agents: Path, monkeypatch):
    import oc_seat_posture as posture

    monkeypatch.setattr(posture, "neon_gate_closed", lambda: None)
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, {"chatgpt"}, FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"
    assert "sol61-xhigh (chatgpt closed by the program's allocator line)" in passed

    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "wall", "claude": "wall", "neon": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-neon-xhigh" and pick["tier"] == "last_resort"

    monkeypatch.setattr(posture, "neon_gate_closed", lambda: "Neon start gate closed (drain)")
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "wall", "claude": "wall", "neon": "cold"}, set(), FAMILIES, agents=agents)
    assert pick is None and any("Neon start gate closed (drain)" in reason for reason in passed)


def test_seat_uses_the_default_ladder_when_none_stored(agents: Path):
    assert O.ladder_rungs({"helpers": {}})[1] is False
    pick, _ = O.choose_seat({"helpers": {}}, {"chatgpt": "hot", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


def test_start_seat_reads_contract_c_receipt_without_timeout(monkeypatch):
    import oc_receipt

    sid = "cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    rec = oc_receipt.build_receipt(
        "ok", session=sid, socket="[ap:SOCKET]", agent="quick-opus55-xhigh", root=P, allocation="created", ignited=True
    )
    seen: dict = {}

    def fake_run(cmd, **kw):
        assert "timeout" not in kw
        seen["cmd"] = list(cmd)
        oc_receipt.write_receipt_file(cmd[cmd.index("--receipt-file") + 1], rec)
        return SimpleNamespace(returncode=0, stdout=f"{sid} M-1\n", stderr="")

    monkeypatch.setattr(O.subprocess, "run", fake_run)
    got, _out, code = O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", P)
    assert got == sid and code == 0
    assert seen["cmd"][2:-2] == [
        "quick", "--agent", "quick-opus55-xhigh", "--socket", "[ap:SOCKET]",
        "--program", P, "--row", O.ROW, "--no-wait", "--json",
    ]
    assert "--keep-open" not in seen["cmd"]
    # Prose-only output with no Contract C receipt file returns None (no prose scraping).
    monkeypatch.setattr(O.subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=f"🚀 {sid}\n", stderr=""))
    assert O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", P)[0] is None


# ------------------------------------------------------------------------------ prompt wording (clock, tower, veto)


def test_clock_tower_and_veto_prompt_wording():
    full_rec = {
        "name": "[ap:ROOTAA] PROGRAM · The composer",
        "quick": False,
        "kind": "full",
        "plan": "[ap:BRF001]",
        "maps": ["[ap:K8FSEV]"],
        "skyview": "[ap:SKYVW1]",
        "skyview_known": True,
        "notes_ap": NOTES_AP,
        "hot_list": {"handle": "[ap:HOT001]"},
    }
    clock_prompt = O.compose_prompt(
        program=P,
        records=full_rec,
        since=NOW - 3 * HOUR,
        until=NOW,
        digest_path="/tmp/d/digest.md",
        previous={"session": "ses_prev", "at": NOW - 3 * HOUR},
        allocator={"state": "active"},
        closed={"chatgpt"},
        note="check tests",
        mode="clock",
    )
    assert clock_prompt.startswith("session_role: WALLCLOCK_OPTIMIZER\n")
    assert f'1. oc.sh optimizer done "{P}" --hot-list "[ap:HOT001]" --next ‹duration|none›' in clock_prompt
    assert "2. oc.sh card --done --covers M-‹n› --close" in clock_prompt

    tower_prompt = O.compose_prompt(program=P, records=full_rec, closed=set(), note="grill rev 1", mode="tower")
    assert "Tower mode" in tower_prompt
    assert "Your primary purpose is correct architecture: your absolute first priority, with no exceptions" in tower_prompt
    assert "SkyView: [ap:SKYVW1] (the program's engine record): read it in full before your first round" in tower_prompt
    assert "never call `oc.sh optimizer done`" in tower_prompt
    assert "oc.sh card --done" not in tower_prompt

    veto_prompt = O.compose_prompt(program=P, records=full_rec, closed=set(), note="draft [ap:SPEC01] rev 2", mode="veto")
    assert veto_prompt.startswith("session_role: SIDE_CHANNEL_VETO\n")
    assert O.VETO_PAGE in veto_prompt
    assert "SkyView: [ap:SKYVW1] (the program's engine record): read it in full before you rule" in veto_prompt
    assert "oc.sh optimizer done" not in veto_prompt


def test_tower_and_veto_starts_leave_optimizer_passes_untouched(tmp_path: Path, agents: Path, monkeypatch, capsys):
    import oc_seat_posture as posture

    monkeypatch.setattr(posture, "AGENTS", agents)
    monkeypatch.setattr(posture, "read_ladders", lambda: (LADDERS, "engine.sqlite3"))
    monkeypatch.setattr(posture, "read_bands", lambda: ({"chatgpt": "hot", "claude": "cold", "neon": "cold"}, "12:00 UTC", None))
    monkeypatch.setattr(posture, "call_families", lambda: dict(FAMILIES))
    monkeypatch.setattr(posture, "neon_gate_closed", lambda: None)

    seen: dict = {}
    monkeypatch.setattr(O, "write_socket", lambda parent, name, content, tags=("prog-recon",): seen.update(parent=parent, name=name, content=content) or "[ap:SOCK99]")
    monkeypatch.setattr(O, "start_seat", lambda agent, socket, program, *, row=O.ROW: (seen.update(agent=agent, row=row) or "ses_started1111111", "ok", 0))

    with Store.open(tmp_path / "t.sqlite3") as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        with st.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, notes_ap, excluded_families) VALUES (?, 'full', 'Demo', 'open', ?, '[]')",
                (P, NOTES_AP),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, seat, holds_seat, covered_seq, close_on_done) VALUES ('ses_lead1111111111', 'opencode', 'conductor', ?, ?, 1, 0, 0)",
                (P, f"program:{P}"),
            )
        env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
        assert O.cmd_start(P, mode="tower", note="grill spec", store=st, env=env, now=NOW) == 0
        assert seen["row"] == O.TOWER_ROW and seen["agent"] == "quick-opus55-xhigh"
        seen.clear()
        assert O.cmd_start(P, mode="veto", note="draft [ap:SPEC02] rev 1", store=st, env=env, now=NOW) == 0
        assert seen["row"] == O.VETO_ROW and seen["agent"] == "quick-neon-xhigh"
        # Dry run writes nothing.
        seen.clear()
        assert O.cmd_start(P, mode="veto", note="draft [ap:SPEC02] rev 1", dry_run=True, store=st, env=env, now=NOW) == 0
        assert "content" not in seen
        assert st.read("SELECT COUNT(*) AS n FROM optimizer_passes")[0]["n"] == 0
        capsys.readouterr()


def test_install_runs_commands_without_timeout(capsys):
    seen_cmds = []

    def fake_run(cmd, **kw):
        assert "timeout" not in kw
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    assert O.install(run=fake_run) == 0
    assert seen_cmds[-2] == ["sudo", "-n", "systemctl", "daemon-reload"]
    assert seen_cmds[-1] == ["sudo", "-n", "systemctl", "enable", "--now", "oc-optimizer.timer"]
    capsys.readouterr()


def test_no_runtime_dispatch_or_deleted_state_imports():
    source = Path(O.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "import oc_launch",
        "import oc_relay",
        "import oc_agy",
        "import oc_meta",
        "from oc_meta import",
        "import oc_stamp",
        "import oc_doorbell",
        "wallclock-state",
        "mutate_state",
        "run_bounded",
        "timeout=",
        "record_kind",
    ):
        assert forbidden not in source, forbidden
