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


def _seed_optimizer_ladders(tx) -> None:
    tx.execute(
        """INSERT INTO alloc_ladders
           (ladder_id, scope_kind, scope_key, ladder_name, roles_json, enabled, pinned, version, updated_at, updated_by)
           VALUES
           ('global:*:wallclock_optimizers', 'global', '*', 'wallclock_optimizers', '["wallclock_optimizers"]', 1, 0, 1, 100.0, 'test'),
           ('global:*:side_channel_veto', 'global', '*', 'side_channel_veto', '["side_channel_veto"]', 1, 0, 1, 100.0, 'test')"""
    )
    tx.execute(
        """INSERT INTO alloc_ladder_rungs
           (ladder_id, tier, ordinal, agent, model, effort, account, route_pool, banned)
           VALUES
           ('global:*:wallclock_optimizers', 'preferred', 0, 'quick-opus55-xhigh', 'anthropic/claude-opus-5-5', 'xhigh', '', 'claude', 0),
           ('global:*:wallclock_optimizers', 'preferred', 1, 'quick-sol61-xhigh', 'openai/gpt-6.1', 'xhigh', '', 'chatgpt', 0),
           ('global:*:wallclock_optimizers', 'last_resort', 0, 'quick-neon-xhigh', 'antigravity/gemini-4-neon', 'xhigh', '', 'neon', 0),
           ('global:*:side_channel_veto', 'preferred', 0, 'quick-neon-xhigh', 'antigravity/gemini-4-neon', 'xhigh', '', 'neon', 0),
           ('global:*:side_channel_veto', 'acceptable', 0, 'quick-opus55-xhigh', 'anthropic/claude-opus-5-5', 'xhigh', '', 'claude', 0)"""
    )


def test_legacy_choose_seat_removed_and_posture_chooser_used(tmp_path: Path):
    from engine.room import Room

    assert not hasattr(O, "choose_seat")
    assert not hasattr(O, "BAND_RANK")
    with Store.open(tmp_path / "seat.sqlite3", create=True) as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        with st.write("alloc") as tx:
            _seed_optimizer_ladders(tx)
        # Background once-over skips Neon when neon_allowed=False and picks first allowed rung.
        seat, passed, err = O._once_over_seat(room=Room.over(st))
        assert err is None and seat is not None
        assert seat["agent"] == "quick-opus55-xhigh"
        assert seat["ladder"] == "global:*:wallclock_optimizers"
        assert passed == []


def test_start_seat_reads_contract_c_receipt_without_timeout(monkeypatch):
    import oc_receipt

    sid = "cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    rec = oc_receipt.build_receipt(
        "ok",
        session=sid,
        socket="[ap:SOCKET]",
        agent="quick-opus55-xhigh",
        root=P,
        allocation="created",
        ignited=True,
        message_id=421,
        ring_id=422,
        ring_to=f"program:{P}",
    )
    seen: dict = {}

    def fake_run(cmd, **kw):
        assert "timeout" not in kw
        seen["cmd"] = list(cmd)
        oc_receipt.write_receipt_file(cmd[cmd.index("--receipt-file") + 1], rec)
        return SimpleNamespace(returncode=0, stdout=f"{sid} M-1\n", stderr="")

    monkeypatch.setattr(O.subprocess, "run", fake_run)
    started = O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", P)
    assert started["session"] == sid and started["returncode"] == 0
    assert (started["message_id"], started["ring_id"], started["ring_to"]) == (421, 422, f"program:{P}")
    assert seen["cmd"][2:-2] == [
        "quick", "--agent", "quick-opus55-xhigh", "--socket", "[ap:SOCKET]",
        "--program", P, "--row", O.ROW, "--no-wait", "--json",
    ]
    assert "--keep-open" not in seen["cmd"]
    # Prose-only output with no Contract C receipt file returns None (no prose scraping).
    monkeypatch.setattr(O.subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=f"🚀 {sid}\n", stderr=""))
    assert O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", P)["session"] is None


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
    assert "permanently, for every program" in tower_prompt
    assert "never hold clearance for an edge case Dan would not care about" in tower_prompt
    assert "Veto the vetoes." in tower_prompt
    assert "I don't care a whit about" in tower_prompt
    assert "one domain model, one writer and one read API" in tower_prompt
    assert "Destination 2" not in tower_prompt
    assert "Engine Room Destination" not in tower_prompt
    assert (
        tower_prompt.index("(1) Overriding everything")
        < tower_prompt.index("(2) Second — do not remove features for the sake of a clean architecture or of avoiding side channels")
        < tower_prompt.index("(3) Third — no side channels, one domain model, one writer and one read API")
    )
    assert "SkyView: [ap:SKYVW1] (the program's engine record): read it in full before your first round" in tower_prompt
    assert "never call `oc.sh optimizer done`" in tower_prompt
    assert "oc.sh card --done" not in tower_prompt

    veto_prompt = O.compose_prompt(program=P, records=full_rec, closed=set(), note="draft [ap:SPEC01] rev 2", mode="veto")
    assert veto_prompt.startswith("session_role: SIDE_CHANNEL_VETO\n")
    assert O.VETO_PAGE in veto_prompt
    assert "three permanent architecture rules" in veto_prompt
    assert "Veto the vetoes." in veto_prompt
    assert "I don't care a whit about" in veto_prompt
    assert "one domain model, one writer and one read API" in veto_prompt
    assert "Destination 2" not in veto_prompt
    assert "Engine Room Destination" not in veto_prompt
    assert (
        veto_prompt.index("(1) Overriding everything")
        < veto_prompt.index("(2) Second — do not remove features for the sake of a clean architecture or of avoiding side channels")
        < veto_prompt.index("(3) Third — no side channels: one domain model, one writer and one read API")
    )
    assert "SkyView: [ap:SKYVW1] (the program's engine record): read it in full before you rule" in veto_prompt
    assert "oc.sh optimizer done" not in veto_prompt


def test_tower_and_veto_starts_leave_optimizer_passes_untouched(tmp_path: Path, monkeypatch, capsys):
    seen: dict = {}
    monkeypatch.setattr(O, "write_socket", lambda parent, name, content, tags=("prog-recon",): seen.update(parent=parent, name=name, content=content) or "[ap:SOCK99]")
    monkeypatch.setattr(
        O,
        "start_seat",
        lambda agent, socket, program, *, row=O.ROW, keep_open=False: (
            seen.update(agent=agent, row=row, keep_open=keep_open)
            or {
                "session": "ses_started1111111",
                "message_id": 501,
                "ring_id": 502,
                "ring_to": f"program:{P}",
                "output": "ok",
                "returncode": 0,
            }
        ),
    )

    with Store.open(tmp_path / "t.sqlite3", create=True) as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        with st.write("alloc") as tx:
            _seed_optimizer_ladders(tx)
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


def test_install_x12_registry_derives_user_manager_and_refuses_bad_registry(tmp_path, monkeypatch, capsys):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(O.Path, "home", classmethod(lambda cls: fake_home))

    user_reg = tmp_path / "opt-user.toml"
    user_reg.write_text(
        '[[units]]\nunit = "oc-optimizer.service"\nowner_unit = "unit9"\n'
        'manager = "user"\nclass = "timer_job"\ntimer = "oc-optimizer.timer"\nhalt_class = "pause"\n',
        encoding="utf-8",
    )
    user_dir = fake_home / ".config" / "systemd" / "user"
    cmds = O.install_commands(registry_path=user_reg)
    assert all(c[0] != "sudo" for c in cmds)
    assert cmds[0] == ["tee", str(user_dir / "oc-optimizer.service")]
    assert cmds[-2] == ["systemctl", "--user", "daemon-reload"]
    assert cmds[-1] == ["systemctl", "--user", "enable", "--now", "oc-optimizer.timer"]

    seen_cmds = []

    def fake_run(cmd, **kw):
        assert "timeout" not in kw
        seen_cmds.append((list(cmd), kw.get("input")))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    assert O.install(dry_run=True, registry_path=user_reg) == 0
    assert "systemctl --user enable --now oc-optimizer.timer" in capsys.readouterr().out
    assert O.install(run=fake_run, registry_path=user_reg) == 0
    assert seen_cmds[0][0] == ["tee", str(user_dir / "oc-optimizer.service")]
    assert "optimizer once-over" in (seen_cmds[0][1] or "")
    assert seen_cmds[-2][0] == ["systemctl", "--user", "daemon-reload"]
    assert seen_cmds[-1][0] == ["systemctl", "--user", "enable", "--now", "oc-optimizer.timer"]
    capsys.readouterr()

    # Missing timer row and unreadable registry refuse before any command runs.
    seen_cmds.clear()
    missing_reg = tmp_path / "opt-missing.toml"
    missing_reg.write_text(
        '[[units]]\nunit = "oc-other.service"\nowner_unit = "unit9"\n'
        'manager = "system"\nclass = "timer_job"\ntimer = "oc-other.timer"\nhalt_class = "pause"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        O.install(run=fake_run, registry_path=missing_reg)
    with pytest.raises(OSError):
        O.install_commands(registry_path=tmp_path / "absent.toml")
    assert seen_cmds == []

    # Target-path mismatch (systemd/user against system registry) refuses before daemon-reload/enable.
    bad_dir = tmp_path / "systemd" / "user"
    bad_dir.mkdir(parents=True)

    def write_runner(cmd, **kw):
        seen_cmds.append((list(cmd), kw.get("input")))
        if cmd[2] == "tee":
            Path(cmd[-1]).write_text(kw.get("input") or "", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        O.install(run=write_runner, unit_dir=bad_dir)
    assert not any("systemctl" in c[0] for c in seen_cmds)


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
