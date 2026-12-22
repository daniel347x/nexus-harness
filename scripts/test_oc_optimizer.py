"""Kept oc_optimizer.py unit tests: recorded-facts digest, seat choice, prompt wording, start_seat, install."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import oc_optimizer as O
import oc_room
from engine import identity
from engine.alloc.schema import ensure as ensure_alloc
from engine.desk.schema import ensure as ensure_desk
from engine.login.schema import ensure as ensure_login
from engine.neon_gate import set_gate as set_neon_gate
from engine.neon_gate.schema import ensure as ensure_neon_gate
from engine.operations.schema import ensure as ensure_operations
from engine.optimizer.schema import ensure as ensure_optimizer
from engine.prog import cards as prog_cards
from engine.purge.schema import ensure as ensure_purge
from engine.state.schema import ensure as ensure_state
from engine.store import Store
from engine.supervision.schema import ensure as ensure_supervision

ROOT = Path(__file__).resolve().parent.parent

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
        "parented IMPL.primary": (worker("w1", [(0, 1)]), "c1", "primary"),
        "helper row": (session("h1", "UNKNOWN", [(0, 1)], row="HELPER.quick"), "w1", "support"),
        "conductor row": (session("c0", "UNKNOWN", [(0, 1)], row="CONDUCTOR"), "c_prev", "support"),
        "audit_impl row": (session("a1", "UNKNOWN", [(0, 1)], row="AUDIT_IMPL.single"), "c1", "support"),
        "undeclared row": (session("x1", "UNKNOWN", [(0, 1)], row="NOT_A_REAL_ROW"), "c1", "not known"),
        "typed implementation": (session("i1", "UNKNOWN", [(0, 1)], purpose="implementation"), None, "primary"),
        "typed support": (session("s1", "IMPLEMENTER", [(0, 1)], row="IMPL.repair", purpose="support"), None, "support"),
        "row IMPL.primary": (worker("p1", [(0, 1)]), None, "primary"),
        "row RESEARCH.explain": (session("r1", "UNKNOWN", [(0, 1)], row="RESEARCH.explain"), None, "support"),
        "row ANALYST.wallclock": (session("o1", "UNKNOWN", [(0, 1)], row=O.ROW), None, "support"),
        "role IMPLEMENTER": (session("p2", "IMPLEMENTER", [(0, 1)]), None, "primary"),
        "role CONDUCTOR": (session("c1", "CONDUCTOR", [(0, 1)]), None, "support"),
        "parent alone without row or role": (session("u0", "UNKNOWN", [(0, 1)]), "w1", "not known"),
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
    assert d["schema"] == "wallclock-digest/2"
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


@pytest.mark.parametrize("verb", ("start", "resume"))
def test_optimizer_parent_help_explains_missing_notes_requirement(verb, capsys):
    """Help exits before command execution and names the conditional capture-parent requirement."""
    with pytest.raises(SystemExit) as exc:
        O.main([verb, "--help"])
    assert exc.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "required when Room.program notes_ap is not recorded" in text
    assert "otherwise uses that pointer" in text


def test_optimizer_module_synopses_explain_the_conditional_parent():
    text = " ".join(O.__doc__.split())
    assert "--socket is required for start and resume when Room.program has no recorded notes_ap" in text
    assert "otherwise the recorded pointer supplies the capture parent" in text


def test_optimizer_veto_start_help_names_its_required_note(capsys):
    """Start help explains the existing veto-only note requirement without running a command."""
    with pytest.raises(SystemExit) as exc:
        O.main(["start", "--help"])
    assert exc.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    note_help = text.split("--note-file NOTE_FILE", 2)[-1].split("--agent AGENT", 1)[0]
    assert "required for veto" in note_help


# ------------------------------------------------------------------------------ seat choice & start_seat


def _ensure_all_schemas(st: Store) -> None:
    ensure_state(st)
    ensure_optimizer(st)
    ensure_alloc(st)
    ensure_purge(st)
    ensure_desk(st)
    prog_cards.ensure(st)
    ensure_supervision(st)
    ensure_operations(st)
    ensure_login(st)
    ensure_neon_gate(st)


def _commission_ladder(
    db_path: Path,
    *,
    name: str,
    mgr_env: dict[str, str],
    preferred: str | None = None,
    acceptable: str | None = None,
    last_resort: str | None = None,
) -> None:
    argv = ["allocator", "ladders", "set", name, "--scope", "global"]
    if preferred:
        argv += ["--preferred", preferred]
    if acceptable:
        argv += ["--acceptable", acceptable]
    if last_resort:
        argv += ["--last-resort", last_resort]
    argv += ["--db", str(db_path), "--json"]
    assert oc_room.main(argv, env=mgr_env) == 0


def test_legacy_choose_seat_removed_and_posture_chooser_used(tmp_path: Path, capsys):
    from engine.room import Room

    assert not hasattr(O, "choose_seat")
    assert not hasattr(O, "BAND_RANK")
    db_path = tmp_path / "seat.sqlite3"
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr00000000001"}
    with Store.open(db_path, create=True) as st:
        _ensure_all_schemas(st)
        with st.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, seat, holds_seat, covered_seq, close_on_done, socket, live_state) "
                "VALUES ('ses_mgr00000000001', 'opencode', 'manager', NULL, 'role:primary', 1, 0, 0, '[ap:MGR001]', 'running')"
            )
        _commission_ladder(
            db_path,
            name="wallclock_optimizers",
            mgr_env=mgr_env,
            preferred="sol61-xhigh,opus55-xhigh",
            acceptable="sol61-max,opus55-max",
            last_resort="neon-xhigh",
        )
        set_neon_gate(st, state="open", expected_version=0, caller="ses_mgr00000000001", env=mgr_env, now=NOW - 10.0)
        capsys.readouterr()

        # Once-over checks pre-capture neon_gate + prefer_quick=True over real bare-rung ladders.
        seat, passed, err = O._once_over_seat(room=Room.over(st))
        assert err is None and seat is not None
        assert seat["agent"] == "quick-sol61-xhigh"
        assert seat["ladder"] == "global:*:wallclock_optimizers"
        assert seat["rung"] == "preferred:0"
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


def test_veto_and_tower_taut_rope_prompt_contracts():
    rec = {
        "name": "[ap:ROOTAA] PROGRAM · Taut rope",
        "quick": False,
        "kind": "full",
        "plan": "[ap:BRF001]",
        "maps": ["[ap:K8FSEV]"],
        "skyview": "[ap:SKYVW1]",
        "skyview_known": True,
        "notes_ap": NOTES_AP,
    }
    veto_prompt = O.compose_prompt(program=P, records=rec, closed=set(), note="draft [ap:SPEC01] rev 1", mode="veto")
    assert "taut rope" in veto_prompt
    assert "no core-data-model side channels on one end and no top-heavy edge-case over-design on the other" in veto_prompt
    assert veto_prompt.index("taut rope") < veto_prompt.index("(1) Overriding everything")
    assert (
        "actively `fail` top-heavy machinery, speculative guards, or transition perfectionism added for such unimportant edge cases"
        in veto_prompt
    )
    assert "`delete: keep simple behavior (at most one Tolerated line)`" in veto_prompt
    assert "this targets the core data model on ordinary paths, not harmless tiny edge-case imperfections" in veto_prompt
    closing = veto_prompt.splitlines()[-1]
    assert "first-class route that keeps the feature" in closing
    assert "`delete: keep simple behavior (at most one Tolerated line)`" in closing
    assert "`no clean fit`" in closing

    tower_prompt = O.compose_prompt(program=P, records=rec, closed=set(), note="grill rev 1", mode="tower")
    r1_overdesign = (
        "Equally, top-heavy machinery, speculative guards, or transition perfectionism added for unimportant "
        "edge cases or transitions also blocks clearance (`not cleared`, route: "
        "`delete: keep simple behavior (at most one Tolerated line)`)."
    )
    assert r1_overdesign in tower_prompt
    assert (
        tower_prompt.index("(1) Overriding everything")
        < tower_prompt.index(r1_overdesign)
        < tower_prompt.index("(2) Second — do not remove features")
    )


def test_tower_and_veto_starts_leave_optimizer_passes_untouched(tmp_path: Path, monkeypatch, capsys):
    seen: dict = {}
    monkeypatch.setattr(O, "write_socket", lambda parent, name, content, tags=("prog-recon",): seen.update(parent=parent, name=name, content=content) or "[ap:SOCK99]")
    monkeypatch.setattr(
        O,
        "start_seat",
        lambda agent, socket, program, *, row=O.ROW, ladder=None, keep_open=False: (
            seen.update(agent=agent, row=row, ladder=ladder, keep_open=keep_open)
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

    db_path = tmp_path / "t.sqlite3"
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr11111111111"}
    with Store.open(db_path, create=True) as st:
        _ensure_all_schemas(st)
        with st.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, notes_ap, excluded_families) VALUES (?, 'full', 'Demo', 'open', ?, '[]')",
                (P, NOTES_AP),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, seat, holds_seat, covered_seq, close_on_done, live_state) VALUES "
                "('ses_lead1111111111', 'opencode', 'conductor', ?, ?, 1, 0, 0, 'running'), "
                "('ses_mgr11111111111', 'opencode', 'manager', NULL, 'role:primary', 1, 0, 0, 'running')",
                (P, f"program:{P}"),
            )
        _commission_ladder(
            db_path,
            name="wallclock_optimizers",
            mgr_env=mgr_env,
            preferred="sol61-xhigh,opus55-xhigh",
            acceptable="sol61-max,opus55-max",
            last_resort="neon-xhigh",
        )
        _commission_ladder(
            db_path,
            name="side_channel_veto",
            mgr_env=mgr_env,
            preferred="neon-xhigh",
            acceptable="opus55-xhigh",
        )
        set_neon_gate(st, state="open", expected_version=0, caller="ses_mgr11111111111", env=mgr_env, now=NOW - 10.0)
        capsys.readouterr()

        env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
        assert O.cmd_start(P, mode="tower", note="grill spec", store=st, env=env, now=NOW) == 0
        assert seen["row"] == O.TOWER_ROW and seen["ladder"] == "global:*:wallclock_optimizers" and seen["agent"] is None
        assert "quick-sol61-xhigh" in seen["name"]
        seen.clear()
        assert O.cmd_start(P, mode="veto", note="draft [ap:SPEC02] rev 1", store=st, env=env, now=NOW) == 0
        assert seen["row"] == O.VETO_ROW and seen["ladder"] == "global:*:side_channel_veto" and seen["agent"] is None
        assert "quick-neon-xhigh" in seen["name"]
        # Dry run writes nothing.
        seen.clear()
        assert O.cmd_start(P, mode="veto", note="draft [ap:SPEC02] rev 1", dry_run=True, store=st, env=env, now=NOW) == 0
        assert "content" not in seen
        assert st.read("SELECT COUNT(*) AS n FROM optimizer_passes")[0]["n"] == 0
        capsys.readouterr()


def _attest_optimizer_unit(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "field_ownership.toml"
    shutil.copyfile(ROOT / "config/field_ownership.toml", cfg)
    cg = tmp_path / "cgroup"
    cg.write_text("0::/system.slice/oc-optimizer.service\n", encoding="utf-8")
    ns = tmp_path / "ns_cgroup"
    if not ns.exists():
        os.symlink(identity.INIT_CGROUP_NS, ns)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def test_clock_tower_and_once_over_use_neon_gate_quick_twins_and_ladder(
    tmp_path: Path, monkeypatch, capsys
):
    """T6: clock/tower/once-over resolve quick-* twins, forward ladder, check require_open, and keep zero background_seat_policy / neon_allowed."""
    import allocator_providers
    import oc_backend
    import oc_client
    import oc_receipt
    import oc_seat
    from engine import state as state_pkg
    from engine.neon_gate import require_open as real_require_open
    from engine.room import Room
    from engine.state import StateRefused, sessions as state_sessions

    db_path = tmp_path / "t6.sqlite3"
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_t6_000001"}
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead_t6_00001"}
    p2 = "[ap:ROOTBB]"
    run_dir = tmp_path / "t6-runs"
    cwd = tmp_path / "t6-cwd"
    run_dir.mkdir()
    cwd.mkdir()

    with Store.open(db_path, create=True) as st:
        _ensure_all_schemas(st)
        with st.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, notes_ap, excluded_families) VALUES "
                "(?, 'full', 'Alpha', 'open', ?, '[]'), "
                "(?, 'full', 'Beta', 'open', '[ap:WORK02]', '[]')",
                (P, NOTES_AP, p2),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, seat, holds_seat, covered_seq, close_on_done, socket, live_state) VALUES "
                "('ses_mgr_t6_000001', 'opencode', 'manager', NULL, 'role:primary', 1, 0, 0, '[ap:MGRT6]', 'running'), "
                "('ses_lead_t6_00001', 'opencode', 'conductor', ?, ?, 1, 0, 0, '[ap:LEAD6]', 'running')",
                (P, f"program:{P}"),
            )

        _commission_ladder(
            db_path,
            name="wallclock_optimizers",
            mgr_env=mgr_env,
            preferred="sol61-xhigh,opus55-xhigh",
            acceptable="sol61-max,opus55-max",
            last_resort="neon-xhigh",
        )
        set_neon_gate(st, state="open", expected_version=0, caller="ses_mgr_t6_000001", env=mgr_env, now=NOW - 20.0)
        capsys.readouterr()

        room = Room.over(st)
        catalog = oc_seat.load_provider_catalog()

        class _RealBirthHost:
            def __init__(self) -> None:
                self.n = 0
                self.agents: dict[str, str | None] = {}

            def call(self, method: str, **params: Any) -> dict[str, Any]:
                self.n += 1
                is_neon = method == "antigravity"
                assert (is_neon and params.get("operation") == "launch") or method == "launch"
                engine = "antigravity" if is_neon else "claude"
                sid = f"{'agy' if is_neon else 'cc'}-66666666-6666-4666-8666-6666666666{self.n:02d}"
                self.agents[sid] = (params.get("start_args") or {}).get("agent")
                core_row = {
                    "id": sid,
                    "engine": engine,
                    "program": params.get("program"),
                    "program_kind": params.get("program_kind") or ("program" if params.get("program") else "freestanding"),
                    "socket": params.get("socket_handle"),
                    "parent": params.get("parent"),
                    "role": params.get("role") or "worker",
                    "requested_model": params.get("model"),
                    "requested_ladder": params.get("requested_ladder"),
                    "requested_rung": params.get("requested_rung"),
                    "generation": 1,
                    "boot_id": "boot-t6",
                    "binding_sha256": hashlib.sha256(f"bind-{sid}".encode()).hexdigest(),
                    "run_dir": str(run_dir),
                    "cwd": str(params.get("cwd") or cwd),
                    "effort": params.get("effort") or "xhigh",
                    "close_on_done": params.get("close_on_done", 1),
                }
                attested_peer = "job:oc-optimizer" if params.get("attested_job_start") else None
                try:
                    with st.write(state_pkg.start_write_modules()) as tx:
                        if is_neon:
                            real_require_open(st, tx=tx)
                        state_sessions.start(
                            tx,
                            core_row=core_row,
                            caller_check=params.get("caller_check"),
                            start_args=params.get("start_args"),
                            catalog=catalog,
                            attested_peer=attested_peer,
                            now=NOW + self.n,
                        )
                except StateRefused as exc:
                    raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
                return {"session": sid}

        birth_host = _RealBirthHost()
        oc_counter = [0]

        def _fake_oc_create(**_kw):
            oc_counter[0] += 1
            return (200, {"id": f"ses_t6_oc_{oc_counter[0]:06d}"})

        monkeypatch.setattr(oc_client, "oc_create_session", _fake_oc_create)
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
        monkeypatch.setattr(
            O,
            "digest",
            lambda program, since=None, until=None, out=None, use_cache=True, *, room=None: (
                tmp_path / "digest.md",
                {"window": {"since": int((NOW - 3 * HOUR) * 1000)}},
            ),
        )

        socket_calls: list[dict[str, Any]] = []

        def _fake_write_socket(parent, title, content, tags=("prog-recon",)):
            idx = len(socket_calls) + 1
            ap = f"[ap:SKT6{idx:02d}]"
            socket_calls.append({"parent": parent, "title": title, "content": content, "ap": ap})
            return ap

        monkeypatch.setattr(O, "write_socket", _fake_write_socket)

        launched_receipts: list[dict[str, Any]] = []
        launched_cmds: list[list[str]] = []

        def _real_cmd_quick_subprocess(cmd, **_kw):
            launched_cmds.append(list(cmd))
            r_idx = cmd.index("--receipt-file")
            receipt_file = cmd[r_idx + 1]
            argv = list(cmd[2:r_idx])
            parsed = oc_seat.build_parser().parse_args(argv)
            rec: dict[str, Any] = {}
            try:
                rc = oc_seat.cmd_quick(
                    parsed,
                    store=st,
                    room=room,
                    host=birth_host,
                    catalog=catalog,
                    env=lead_env,
                    receipt=rec,
                )
            except oc_backend.SeatError as exc:
                return SimpleNamespace(returncode=int(exc.exit_code or 1), stdout="", stderr=str(exc))
            if rc == 0:
                launched_receipts.append(dict(rec))
                oc_receipt.write_receipt_file(receipt_file, oc_receipt.build_receipt("ok", **rec))
            return SimpleNamespace(returncode=rc, stdout=f"{rec.get('session', '')} M-1\n", stderr="")

        monkeypatch.setattr(O.subprocess, "run", _real_cmd_quick_subprocess)

        # (a) Normal open Sol/Opus on cmd_start(clock), cmd_start(tower), and cmd_once_over:
        # all three resolve quick-sol61-xhigh (not bare sol61-xhigh), forward ladder, and stamp provenance.
        assert O.cmd_start(P, mode="clock", store=st, env=lead_env, now=NOW) == 0
        assert O.cmd_start(P, mode="tower", note="flight", store=st, env=lead_env, now=NOW + 1) == 0
        assert "--ladder" in launched_cmds[0] and launched_cmds[0][launched_cmds[0].index("--ladder") + 1] == "global:*:wallclock_optimizers" and "--agent" not in launched_cmds[0]
        assert "--ladder" in launched_cmds[1] and launched_cmds[1][launched_cmds[1].index("--ladder") + 1] == "global:*:wallclock_optimizers" and "--agent" not in launched_cmds[1]
        assert launched_receipts[0]["agent"] == "quick-sol61-xhigh"
        assert launched_receipts[1]["agent"] == "quick-sol61-xhigh"
        assert socket_calls[0]["title"].endswith(" · quick-sol61-xhigh")
        assert socket_calls[1]["title"].endswith(" · quick-sol61-xhigh")
        clock_row = room.session(launched_receipts[0]["session"], live=False)["data"]
        tower_row = room.session(launched_receipts[1]["session"], live=False)["data"]
        assert clock_row["requested_ladder"] == "global:*:wallclock_optimizers"
        assert clock_row["requested_rung"] == "preferred:0"
        assert clock_row["row"] == O.ROW
        assert tower_row["requested_ladder"] == "global:*:wallclock_optimizers"
        assert tower_row["requested_rung"] == "preferred:0"
        assert tower_row["row"] == O.TOWER_ROW
        capsys.readouterr()

        _attest_optimizer_unit(tmp_path, monkeypatch)
        assert O.cmd_once_over(store=st, now=NOW + 2, env={}, write=_fake_write_socket, host=birth_host, catalog=catalog) == 0
        assert socket_calls[-1]["title"].endswith(" · quick-sol61-xhigh")
        oo_sids = [s["id"] for s in room.running_sessions(live=False)["items"] if s.get("started_by_job") == O.ONCE_OVER_JOB]
        assert len(oo_sids) == 1
        oo_row = room.session(oo_sids[0], live=False)["data"]
        assert oo_row["engine"] == "opencode"
        assert oo_row["requested_ladder"] == "global:*:wallclock_optimizers"
        assert oo_row["requested_rung"] == "preferred:0"
        # Close that once-over session cleanly so subsequent subcases can launch fresh once-overs.
        with st.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = ?", (oo_sids[0],))
        capsys.readouterr()

        # (b) Neon-only wallclock_optimizers + live config/allocator-providers.json + neon_gate='open' on cmd_once_over:
        # once-over admits quick-neon-xhigh (last_resort:0), matching oc_seat.cmd_quick.
        _commission_ladder(db_path, name="wallclock_optimizers", mgr_env=mgr_env, last_resort="neon-xhigh")
        capsys.readouterr()
        assert O.cmd_once_over(store=st, now=NOW + 4, env={}, write=_fake_write_socket, host=birth_host, catalog=catalog) == 0
        assert socket_calls[-1]["title"].endswith(" · quick-neon-xhigh")
        oo_neon_sids = [s["id"] for s in room.running_sessions(live=False)["items"] if s.get("started_by_job") == O.ONCE_OVER_JOB]
        assert len(oo_neon_sids) == 1
        oo_neon = room.session(oo_neon_sids[0], live=False)["data"]
        assert birth_host.agents[oo_neon_sids[0]] == "quick-neon-xhigh"
        assert oo_neon["engine"] == "antigravity"
        assert oo_neon["requested_ladder"] == "global:*:wallclock_optimizers"
        assert oo_neon["requested_rung"] == "last_resort:0"
        with st.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = ?", (oo_neon_sids[0],))
        capsys.readouterr()

        # (c) Same Neon-only wallclock_optimizers with neon_gate='closed' -> waiting exit 0 with zero socket written.
        set_neon_gate(st, state="closed", expected_version=1, caller="ses_mgr_t6_000001", env=mgr_env, now=NOW + 6)
        sockets_before = len(socket_calls)
        assert O.cmd_once_over(store=st, now=NOW + 7, env={}, write=_fake_write_socket, host=birth_host, catalog=catalog) == 0
        out_c = capsys.readouterr().out
        assert len(socket_calls) == sockets_before
        assert "neon_gate_closed" in out_c

    # Mechanical AST check: zero background_seat_policy imports or neon_allowed literals/params in scripts/oc_optimizer.py.
    source = Path(O.__file__).read_text(encoding="utf-8")
    assert "background_seat_policy" not in source
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            all_args = list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs)
            for arg in all_args:
                assert arg.arg != "neon_allowed", f"leftover neon_allowed parameter on {node.name}"
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                assert kw.arg != "neon_allowed", f"leftover neon_allowed keyword at line {node.lineno}"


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


def test_veto_author_session_excludes_author_family(tmp_path: Path, monkeypatch, capsys):
    """[ap:KPWSZC]: --author-session on --mode veto excludes the author's maker family from choose_seat."""
    import oc_seat
    from engine.room import Room

    db_path = tmp_path / "veto_author.sqlite3"
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr_va_000001"}
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead_va_00001"}

    with Store.open(db_path, create=True) as st:
        _ensure_all_schemas(st)
        with st.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, notes_ap, excluded_families) VALUES "
                "(?, 'quick', 'Veto Author Test', 'open', ?, '[]')",
                (P, NOTES_AP),
            )
            tx.execute(
                "INSERT INTO sessions (id, engine, role, program, seat, holds_seat, covered_seq, close_on_done, socket, live_state, model, requested_model) VALUES "
                "('ses_mgr_va_000001', 'opencode', 'manager', NULL, 'role:primary', 1, 0, 0, '[ap:MGRVA]', 'running', NULL, 'openai/gpt-6.1-sol'), "
                "('ses_lead_va_00001', 'opencode', 'conductor', ?, ?, 1, 0, 0, '[ap:LEADVA]', 'running', NULL, 'openai/gpt-6.1-sol'), "
                "('agy-11111111-1111-4111-8111-111111111111', 'antigravity', 'worker', ?, NULL, 0, 0, 1, '[ap:AUTH01]', 'stopped', 'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon'), "
                "('cc-22222222-2222-4222-8222-222222222222', 'claude', 'worker', ?, NULL, 0, 0, 1, '[ap:AUTH02]', 'stopped', 'anthropic/claude-opus-5-6', 'anthropic/claude-opus-5-6'), "
                "('ses_gpt_author_01', 'opencode', 'worker', ?, NULL, 0, 0, 1, '[ap:AUTH03]', 'stopped', NULL, 'openai/gpt-6.1-sol'), "
                "('ses_nomodel_00001', 'opencode', 'worker', ?, NULL, 0, 0, 1, '[ap:AUTH04]', 'stopped', NULL, NULL)",
                (P, f"program:{P}", P, P, P, P),
            )
        _commission_ladder(
            db_path,
            name="side_channel_veto",
            mgr_env=mgr_env,
            preferred="neon-xhigh",
            acceptable="opus56-xhigh",
            last_resort="",
        )
        set_neon_gate(st, state="open", expected_version=0, caller="ses_mgr_va_000001", env=mgr_env, now=NOW - 10.0)
        capsys.readouterr()

        room = Room.over(st)
        catalog = oc_seat.load_provider_catalog()

        # Neon author -> refuses gemini family -> selects Opus 5.6.
        rc_neon = O.cmd_start(
            P,
            mode="veto",
            note="draft [ap:SPEC01] rev 1",
            author_session="agy-11111111-1111-4111-8111-111111111111",
            dry_run=True,
            store=st,
            room=room,
            env=lead_env,
            now=NOW,
            catalog=catalog,
        )
        out_neon = capsys.readouterr().out
        assert rc_neon == 0, out_neon
        assert "quick-opus56-xhigh" in out_neon
        assert "same_family_as_author" in out_neon

        # Claude author -> refuses claude family -> selects Neon.
        rc_claude = O.cmd_start(
            P,
            mode="veto",
            note="draft [ap:SPEC01] rev 1",
            author_session="cc-22222222-2222-4222-8222-222222222222",
            dry_run=True,
            store=st,
            room=room,
            env=lead_env,
            now=NOW,
            catalog=catalog,
        )
        out_claude = capsys.readouterr().out
        assert rc_claude == 0, out_claude
        assert "quick-neon-xhigh" in out_claude

        # OpenCode author (model=None, requested_model='openai/gpt-6.1-sol') resolves gpt family cleanly.
        refused_gpt = O._precheck_veto_author_family(room, "ses_gpt_author_01", catalog=catalog)
        assert refused_gpt and all(r["reason"] == "same_family_as_author" for r in refused_gpt)
        assert any(r["model"] == "openai/gpt-6.1-sol" for r in refused_gpt)

        # Missing session, missing model, or non-veto mode refuse loudly (exit 2).
        assert O.cmd_start(
            P, mode="veto", note="draft [ap:SPEC01]", author_session="ses_missing_999",
            dry_run=True, store=st, room=room, env=lead_env, now=NOW, catalog=catalog,
        ) == 2
        assert O.cmd_start(
            P, mode="veto", note="draft [ap:SPEC01]", author_session="ses_nomodel_00001",
            dry_run=True, store=st, room=room, env=lead_env, now=NOW, catalog=catalog,
        ) == 2
        assert O.cmd_start(
            P, mode="clock", author_session="agy-11111111-1111-4111-8111-111111111111",
            dry_run=True, store=st, room=room, env=lead_env, now=NOW, catalog=catalog,
        ) == 2
        capsys.readouterr()


def test_cleanliness_transcript_checks_all_three_engines_and_false_alarm_exclusions(monkeypatch):
    """Checks 2–5: Claude/OpenCode/Neon truncations, MCP errors, unpaged searches, error bursts & write resets."""
    import oc_claude_view

    oc_msgs = [
        # Prose quoting *_guard.txt with metadata.truncated=False must NOT be flagged.
        {
            "type": "assistant",
            "content": [
                {
                    "type": "tool",
                    "name": "read",
                    "state": {
                        "status": "completed",
                        "input": {"path": "/scratch/notes.md"},
                        "content": [{"type": "text", "text": "quoted tool-output/tool_deadbeef_guard.txt here"}],
                        "metadata": {"truncated": False},
                    },
                },
                # Typed OpenCode truncation (unreferenced -> flagged as read truncation).
                {
                    "type": "tool",
                    "name": "workflowy_node",
                    "state": {
                        "status": "completed",
                        "input": {"verb": "read", "params": {"node_handle": "[ap:SPEC01]"}},
                        "content": [{"type": "text", "text": "stub"}],
                        "metadata": {"truncated": True, "outputPath": "/tmp/tool_abc_guard.txt", "stubTotalBytes": 90000},
                    },
                },
                # Describe output mentioning PAGINATION ACTIVE must NOT be flagged.
                {
                    "type": "tool",
                    "name": "workflowy_slice_group",
                    "state": {
                        "status": "completed",
                        "input": {"verb": "describe", "params": {"of": "sift"}},
                        "content": [{"type": "text", "text": "opens with PAGINATION ACTIVE banner"}],
                    },
                },
                # Read-verb ECONNRESET must NOT be flagged as unverified write reset.
                {
                    "type": "tool",
                    "name": "workflowy_node",
                    "state": {
                        "status": "error",
                        "input": {"verb": "read", "params": {"node_handle": "[ap:READ01]"}},
                        "error": "ECONNRESET: socket hang up",
                    },
                },
                # Write-verb ECONNRESET without subsequent read MUST be flagged.
                {
                    "type": "tool",
                    "name": "workflowy_node",
                    "state": {
                        "status": "error",
                        "input": {"verb": "edit", "params": {"node_handle": "[ap:WRIT01]"}},
                        "error": "Connection lost while reading the response: ECONNRESET",
                    },
                },
            ],
        }
    ]
    # Claude conversation projected via real transcript_messages carrying persistedOutputPath!
    cc_records = [
        {
            "type": "assistant",
            "uuid": "u-a1",
            "timestamp": "2026-12-22T10:00:00Z",
            "message": {
                "id": "m1",
                "model": "claude-opus-5-6",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "mcp__workflowy__node", "input": {"verb": "read", "params": {"node_handle": "[ap:CLSPEC]"}}},
                    {"type": "tool_use", "id": "t2", "name": "mcp__workflowy__node", "input": {"verb": "search", "params": {"node_handle": "[ap:BIVE2U]", "query": "emergency", "max_matches": 24}}},
                    {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "rg foo scripts/"}},
                ],
            },
        },
        {
            "type": "user",
            "uuid": "u-u1",
            "timestamp": "2026-12-22T10:00:01Z",
            "toolUseResult": {"persistedOutputPath": "/home/u/.claude/tool-results/t1.txt", "persistedOutputSize": 75000},
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "preview", "is_error": False},
                ],
            },
        },
        {
            "type": "user",
            "uuid": "u-u2",
            "timestamp": "2026-12-22T10:00:02Z",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "t2", "content": "PAGINATION ACTIVE. page 1 (matches 1-24); offset=24", "is_error": False},
                    {"type": "tool_result", "tool_use_id": "t3", "content": "Exit code 1", "is_error": True},
                ],
            },
        },
    ]
    cc_msgs = oc_claude_view.transcript_messages(cc_records)
    agy_msgs = [
        {
            "type": "assistant",
            "content": [
                {
                    "type": "tool",
                    "name": "mcp_workflowy_node",
                    "state": {
                        "status": "error",
                        "input": {"verb": "read"},
                        "error": 'unknown tool: "mcp_workflowy_node"',
                    },
                },
                {
                    "type": "tool",
                    "name": "mcp_workflowy_anchor",
                    "state": {
                        "status": "completed",
                        "input": {"verb": "dock.render", "params": {"dock_handle": "[ap:K8FSEV]"}},
                        "content": [{
                            "type": "text",
                            "text": (
                                "Created At: 2026-12-22T10:00:00Z\nCompleted At: 2026-12-22T10:00:01Z\n"
                                "The tool's output was truncated due to being too long. "
                                "You can find the full output in a file at "
                                "file:///home/u/.gemini/antigravity-cli/brain/cid/.system_generated/steps/5/output.txt."
                            ),
                        }],
                    },
                },
                # Interruption display excluded (§3.2).
                {
                    "type": "tool",
                    "name": "read_file",
                    "state": {
                        "status": "error",
                        "input": {"Path": "/x"},
                        "error": "[Tool call interrupted: the session ended before this call's output]",
                    },
                },
                # 3x repeated run_command errors with Created At: headers must normalize and group into a burst.
                *[
                    {
                        "type": "tool",
                        "name": "run_command",
                        "state": {
                            "status": "error",
                            "input": {"CommandLine": "oc.sh bad"},
                            "error": f"Created At: 2026-12-22T10:00:0{n}Z\nCompleted At: 2026-12-22T10:00:0{n}Z\noc.sh: command not found",
                        },
                    }
                    for n in range(3)
                ],
            ],
        }
    ]
    convs = {
        "ses_oc": {"messages": oc_msgs},
        "cc-01": {"messages": cc_msgs},
        "agy-01": {"messages": agy_msgs},
    }
    monkeypatch.setattr(oc_claude_view, "conversation", lambda sid, **kw: convs[sid])

    agg = O._aggregate_session_scans(
        [
            {"id": "ses_oc", "engine": "opencode"},
            {"id": "cc-01", "engine": "claude"},
            {"id": "agy-01", "engine": "antigravity", "stop_kind": "failed", "stop_note": "Workflowy MCP unavailable"},
        ],
        room=object(),
    )
    assert len(agg["failed_stops"]) == 1 and agg["failed_stops"][0]["sid"] == "agy-01"
    assert len(agg["mcp_missing"]) == 1 and agg["mcp_missing"][0]["sid"] == "agy-01"
    # All three engines produced one typed read truncation each; prose *_guard.txt excluded.
    assert sorted(t["sid"] for t in agg["read_truncations"]) == ["agy-01", "cc-01", "ses_oc"]
    # Only Claude's real search flagged (OpenCode's describe excluded).
    assert len(agg["unpaged_searches"]) == 1 and agg["unpaged_searches"][0]["sid"] == "cc-01"
    # Only write-verb ECONNRESET flagged (read-verb excluded).
    assert len(agg["unverified_write_resets"]) == 1 and agg["unverified_write_resets"][0]["handle"] == "[ap:WRIT01]"
    # Only the 3x normalized run_command burst flagged (rg exit 1 and interruption excluded).
    assert len(agg["error_bursts"]) == 1 and agg["error_bursts"][0]["count"] == 3
    assert agg["error_bursts"][0]["error"] == "oc.sh: command not found"


def test_check6_room_waits_covered_vs_passed_seq_and_healthy_hold():
    """Check 6: covered_seq compares with passed_seq, stopped recipients always flag, active Hold suppresses due rings on role:primary."""

    class FakeRoom:
        def __init__(self, hold_mode: str) -> None:
            self.hold_mode = hold_mode
            self._sessions = {
                "cc-live-run": {"id": "cc-live-run", "live_state": "running", "covered_seq": 5, "stop_kind": "done"},
                "cc-live-wait": {"id": "cc-live-wait", "live_state": "running", "covered_seq": 1, "stop_kind": "waiting"},
                "agy-stopped-01": {"id": "agy-stopped-01", "live_state": "stopped", "covered_seq": 0, "stop_kind": None},
                "cc-stopped-gone": {"id": "cc-stopped-gone", "live_state": "stopped", "covered_seq": 2, "stop_kind": "done"},
            }
            self._messages = {
                38273: {"id": 38273, "state": "passed", "to": "cc-live-run", "passed_to": "cc-live-run", "passed_seq": 5},
                35203: {"id": 35203, "state": "passed", "to": "agy-stopped-01", "passed_to": "agy-stopped-01", "passed_seq": 1},
                38300: {"id": 38300, "state": "passed", "to": "cc-live-wait", "passed_to": "cc-live-wait", "passed_seq": 2},
            }

        def manager_away(self):
            return {"ok": True, "data": {"mode": self.hold_mode}}

        def session(self, sid, *, live=False):
            row = self._sessions.get(sid)
            return {"ok": True, "data": row} if row else {"ok": False, "error": {"code": "not_found"}}

        def message(self, mid):
            row = self._messages.get(int(mid))
            return {"ok": True, "data": row} if row else {"ok": False, "error": {"code": "not_found"}}

    running = [
        {
            "id": "cc-primary-mgr",
            "holds_seat": True,
            "seat": "role:primary",
            "program": None,
            "role": "manager",
            "oldest_refused": None,
            "waiting_rings": [
                {"id": 9001, "wake": "covered:38273"},        # due on running recipient (held during Hold)
                {"id": 9002, "wake": f"at:{NOW - 1200}"},     # overdue at: (held during Hold)
                {"id": 9003, "wake": "gone:cc-live-run"},     # healthy live watch -> NEVER flagged
                {"id": 9004, "wake": "gone:cc-stopped-gone"}, # dead gone: -> ALWAYS flagged
            ],
        },
        {
            "id": "agy-waiter",
            "holds_seat": False,
            "seat": None,
            "program": P,
            "role": "worker",
            "oldest_refused": {"id": 8888, "refused_why": "no_authority"},
            "waiting_rings": [
                {"id": 9010, "wake": "covered:35203"},        # stopped recipient (passed_seq=1, covered_seq=0) -> ALWAYS flagged
                {"id": 9011, "wake": "covered:38300"},        # running uncovered (covered_seq=1 < passed_seq=2) -> quiet
                {"id": 9012, "wake": "covered:38273"},        # due on non-primary -> ALWAYS flagged even during Hold
            ],
        },
    ]

    # Active Hold: M-9001 and M-9002 on role:primary are suppressed; M-9004 (gone stopped), M-9010 (stopped recipient),
    # M-9012 (non-primary due), and refused M-8888 are flagged; M-9003 (active gone:) and M-9011 (uncovered) stay quiet.
    res_hold = O._check_room_waits(FakeRoom("holding"), running, NOW)
    assert res_hold["hold_mode"] == "holding"
    assert sorted(r["ring_id"] for r in res_hold["stale_rings"]) == [9004, 9010, 9012]
    assert [m["message_id"] for m in res_hold["refused_messages"]] == [8888]

    # Not holding: M-9001 and M-9002 on role:primary ARE flagged as well.
    res_open = O._check_room_waits(FakeRoom("not_holding"), running, NOW)
    assert sorted(r["ring_id"] for r in res_open["stale_rings"]) == [9001, 9002, 9004, 9010, 9012]


def test_cleanliness_quiet_rendering_and_once_over_brief():
    quiet_clean = {
        "quiet": True,
        "sessions_scanned": 4,
        "engines": {"antigravity": 2, "claude": 2},
        "arrival": {
            "program": P,
            "kind": "full",
            "seat_number": 3,
            "snapshot_timestamp": "2026-12-22T14:00:00Z",
            "snapshot_error": None,
            "root_in_snapshot": True,
            "root_bytes": 4096,
            "state_handle": "[ap:STAT01]",
            "state_bytes": 8192,
            "state_error": None,
            "brief_bytes": 2048,
            "skyview_bytes": None,
            "card_bytes": 512,
            "open_owed_count": 0,
            "open_owed_bytes": 0,
            "max_owed_bytes": 0,
            "large_pages": [],
            "frozen_large_count": 0,
        },
        "waits": {"hold_mode": "not_holding", "stale_rings": [], "refused_messages": []},
    }
    rendered = "\n".join(O._render_cleanliness(quiet_clean))
    assert "## Program cleanliness & handoff signals" in rendered
    assert "ConductorState [ap:STAT01] 8.0 KiB" in rendered
    assert "Cleanliness signals: quiet (4 sessions scanned: antigravity:2, claude:2)" in rendered

    brief = O.once_over_brief(
        NOW,
        [{"program": P, "title": "Alpha", "kind": "full", "last_done": None, "last_skip": None, "open_clock_passes": []}],
        cleanliness={
            "window_hours": 6,
            "snapshot_error": None,
            "arrivals": [quiet_clean["arrival"]],
            "sessions_scanned": 5,
            "engines": {"claude": 3, "opencode": 2},
            "failed_stops": [],
            "mcp_missing": [],
            "error_bursts": [],
            "unverified_write_resets": [],
            "unpaged_searches": [],
            "unread": [],
            "waits": {"hold_mode": "not_holding", "stale_rings": [], "refused_messages": []},
        },
    )
    assert "## Fleet cleanliness rollup (last 6h)" in brief
    assert "all open programs quiet" in brief
    assert "Session & Room signals: quiet (5 sessions scanned: claude:3, opencode:2)" in brief

    # C10: read_truncations alone makes the fleet rollup expose frontier-judged candidates rather than quiet.
    fleet_with_trunc = O.once_over_brief(
        NOW,
        [{"program": P, "title": "Alpha", "kind": "full", "last_done": None, "last_skip": None, "open_clock_passes": []}],
        cleanliness={
            "window_hours": 6,
            "snapshot_error": None,
            "arrivals": [quiet_clean["arrival"]],
            "sessions_scanned": 2,
            "engines": {"antigravity": 1, "claude": 1},
            "failed_stops": [],
            "mcp_missing": [],
            "read_truncations": [
                {
                    "sid": "agy-trunc01",
                    "msg_idx": 14,
                    "tool": "mcp_workflowy_node",
                    "target": "read [ap:SPEC01]",
                    "bytes": 65536,
                }
            ],
            "shell_truncations_by_sid": {"agy-trunc01": 2},
            "error_bursts": [],
            "unverified_write_resets": [],
            "unpaged_searches": [],
            "unread": [],
            "untimed": [],
            "sessions_errors": [],
            "waits": {"hold_mode": "not_holding", "errors": [], "stale_rings": [], "refused_messages": []},
        },
    )
    assert "Session & Room signals: quiet" not in fleet_with_trunc
    assert "unread read-truncation candidates (frontier-judged — read tools: 1, shell/search: 2):" in fleet_with_trunc
    assert "agy-trunc01 msg #14 · mcp_workflowy_node read [ap:SPEC01] · 64.0 KiB" in fleet_with_trunc


def test_clock_prompt_and_fleet_doctrine_cite_cleanliness_clause():
    rec = {
        "name": "[ap:ROOTAA] PROGRAM · Cleanliness",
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
        records=rec,
        since=NOW - 3 * HOUR,
        until=NOW,
        digest_path="/tmp/d/digest.md",
        previous=None,
        allocator={"state": "active"},
        closed=set(),
        note="check cleanliness",
        mode="clock",
    )
    assert O.CLEANLINESS_CLAUSE == "[ap:DP9V2W]"
    assert O.CLEANLINESS_CLAUSE in clock_prompt
    assert "## Cleanliness & handoff" in clock_prompt
    assert "oc.sh steer --manager --asks" not in clock_prompt

    tower_prompt = O.compose_prompt(program=P, records=rec, closed=set(), note="grill rev 1", mode="tower")
    veto_prompt = O.compose_prompt(program=P, records=rec, closed=set(), note="draft rev 1", mode="veto")
    assert O.CLEANLINESS_CLAUSE not in tower_prompt
    assert O.CLEANLINESS_CLAUSE not in veto_prompt

    fleet_doc = (Path(O.__file__).resolve().parents[1] / "agents" / "memory" / "fleet-optimizer.md").read_text(
        encoding="utf-8"
    )
    assert O.CLEANLINESS_CLAUSE in fleet_doc
    assert "oc.sh steer --manager --asks" not in fleet_doc


def test_cleanliness_room_failures_and_partial_pages_never_quiet(monkeypatch):
    """Veto [ap:E62VJN] #1 & C6: failed or partial Room reads stay explicitly `not known`, never zero, not-found, or quiet."""
    import oc_claude_view

    monkeypatch.setattr(oc_claude_view, "conversation", lambda sid, **kw: {"messages": []})
    good_snap = {
        "error": None,
        "snapshot_timestamp": "2026-12-22T15:00:00Z",
        "nodes": {"root-id": {"id": "root-id", "name": f"{P} PROGRAM · Alpha", "note": "", "parent_id": None}},
        "wf": {
            "programs": {"root-id": {"handle": P}},
            "identities": {"root-id": {"handle": P, "program": P, "title": "Alpha"}},
            "nodes": {"root-id": 1024},
        },
    }

    class BaseRoom:
        def __init__(self, **overrides):
            self.ov = overrides

        def program(self, handle, *, live=False):
            if "program" in self.ov:
                return self.ov["program"]
            return {"ok": True, "data": {"id": handle, "kind": "full", "lead_state": {"seat_number": 1}}}

        def card(self, handle):
            if "card" in self.ov:
                return self.ov["card"]
            return {"ok": False, "error": {"code": "not_found", "message": "no card yet"}}

        def owed(self, *, program=None, state=None, limit=100, cursor=None):
            fn = self.ov.get("owed")
            if callable(fn):
                return fn(cursor)
            if fn is not None:
                return fn
            return {"ok": True, "items": [], "has_more": False, "next_cursor": None}

        def running_sessions(self, *, program=None, live=False):
            if "running_sessions" in self.ov:
                return self.ov["running_sessions"]
            return {"ok": True, "items": []}

        def sessions_overlapping(self, since, until, *, program=None, limit=500, cursor=None):
            fn = self.ov.get("sessions_overlapping")
            if callable(fn):
                return fn(cursor)
            if fn is not None:
                return fn
            return {"ok": True, "items": [], "has_more": False, "next_cursor": None}

        def manager_away(self):
            if "manager_away" in self.ov:
                return self.ov["manager_away"]
            return {"ok": True, "data": {"mode": "not_holding"}}

        def session(self, sid, *, live=False):
            if "session" in self.ov:
                return self.ov["session"](sid) if callable(self.ov["session"]) else self.ov["session"]
            return {"ok": False, "error": {"code": "not_found", "message": f"{sid} not found"}}

        def message(self, mid):
            if "message" in self.ov:
                return self.ov["message"](mid) if callable(self.ov["message"]) else self.ov["message"]
            return {"ok": False, "error": {"code": "not_found", "message": f"M-{mid} not found"}}

    err = {"ok": False, "error": {"code": "unknown_coverage", "message": "table absent"}}

    # 1. Clean baseline with explicit card not_found is genuinely quiet.
    clean_ok = O.build_program_cleanliness(P, BaseRoom(), [], now=NOW, snap=good_snap)
    assert clean_ok["quiet"] is True
    assert clean_ok["arrival"]["card_present"] is False
    assert "Card none" in "\n".join(O._render_cleanliness(clean_ok))

    # 2. Owed page 1 failure -> not known, never open Owed 0, never quiet.
    c_owed = O.build_program_cleanliness(P, BaseRoom(owed=err), [], now=NOW, snap=good_snap)
    assert c_owed["quiet"] is False
    assert c_owed["arrival"]["open_owed_count"] is None
    assert "unknown_coverage" in c_owed["arrival"]["owed_error"]
    txt_owed = "\n".join(O._render_cleanliness(c_owed))
    assert "open Owed not known:" in txt_owed
    assert "open Owed 0" not in txt_owed
    assert "Cleanliness signals: quiet" not in txt_owed

    # 3. Owed partial paged read (page 1 ok + has_more=True, page 2 fails) -> never 0 or partial count, never quiet.
    def _partial_owed(cursor):
        if cursor is None:
            return {"ok": True, "items": [{"owed_id": "o1", "text": "hello"}], "has_more": True, "next_cursor": "p2"}
        return err

    c_owed_part = O.build_program_cleanliness(P, BaseRoom(owed=_partial_owed), [], now=NOW, snap=good_snap)
    assert c_owed_part["quiet"] is False
    assert c_owed_part["arrival"]["open_owed_count"] is None
    assert c_owed_part["arrival"]["max_owed_bytes"] is None
    assert "open Owed not known:" in "\n".join(O._render_cleanliness(c_owed_part))

    # 4. Card or program failure -> not known, never quiet.
    c_card = O.build_program_cleanliness(P, BaseRoom(card=err), [], now=NOW, snap=good_snap)
    assert c_card["quiet"] is False and "Card not known:" in "\n".join(O._render_cleanliness(c_card))
    c_prog = O.build_program_cleanliness(P, BaseRoom(program=err), [], now=NOW, snap=good_snap)
    assert c_prog["quiet"] is False and "program not known:" in "\n".join(O._render_cleanliness(c_prog))

    # 5. running_sessions failing -> waits not known, never quiet.
    c_run = O.build_program_cleanliness(P, BaseRoom(running_sessions=err), [], now=NOW, snap=good_snap)
    assert c_run["quiet"] is False
    assert c_run["waits"]["errors"]
    txt_run = "\n".join(O._render_cleanliness(c_run))
    assert "not known:" in txt_run and "Cleanliness signals: quiet" not in txt_run

    # 6. manager_away failing -> never assumed not_holding (held primary rings NOT flagged stale), never quiet.
    primary_row = {
        "id": "cc-primary",
        "holds_seat": True,
        "seat": "role:primary",
        "program": None,
        "role": "manager",
        "oldest_refused": None,
        "waiting_rings": [
            {"id": 9101, "wake": "covered:38273"},
            {"id": 9102, "wake": f"at:{NOW - 1200}"},
        ],
    }
    room_away_err = BaseRoom(
        running_sessions={"ok": True, "items": [primary_row]},
        manager_away=err,
        message={"ok": True, "data": {"id": 38273, "state": "passed", "passed_to": "cc-rec", "passed_seq": 5}},
        session={"ok": True, "data": {"id": "cc-rec", "live_state": "running", "covered_seq": 5, "stop_kind": "done"}},
    )
    c_away = O.build_program_cleanliness(P, room_away_err, [], now=NOW, snap=good_snap)
    assert c_away["quiet"] is False
    assert c_away["waits"]["stale_rings"] == []
    assert any("manager_away" in e for e in c_away["waits"]["errors"])

    # 7. Room.session & Room.message errors -> never reported as "not found", stays not known.
    worker_row = {
        "id": "agy-w1",
        "holds_seat": False,
        "seat": None,
        "program": P,
        "role": "worker",
        "oldest_refused": None,
        "waiting_rings": [
            {"id": 9201, "wake": "gone:cc-alive"},
            {"id": 9202, "wake": "covered:40001"},
        ],
    }
    room_lookup_err = BaseRoom(
        running_sessions={"ok": True, "items": [worker_row]},
        session=err,
        message=err,
    )
    w_res = O._check_room_waits(room_lookup_err, [worker_row], NOW)
    assert w_res["stale_rings"] == []
    assert len(w_res["errors"]) == 2
    assert all("unknown_coverage" in e for e in w_res["errors"])

    # 8. Fleet _build_fleet_cleanliness with partial sessions_overlapping failure -> never quiet (0 sessions scanned).
    def _partial_overlap(cursor):
        if cursor is None:
            return {"ok": True, "items": [{"id": "cc-1", "engine": "claude", "program": P}], "has_more": True, "next_cursor": "p2"}
        return err

    monkeypatch.setattr(O, "_snapshot_wfsize", lambda room: good_snap)
    fleet_part = O._build_fleet_cleanliness(BaseRoom(sessions_overlapping=_partial_overlap), [{"id": P}], now=NOW)
    assert fleet_part["sessions_scanned"] is None
    assert fleet_part["sessions_errors"]
    fleet_txt = "\n".join(O._render_fleet_cleanliness(fleet_part))
    assert "Session scan: not known:" in fleet_txt
    assert "Session & Room signals: quiet" not in fleet_txt


def test_cleanliness_absent_snapshot_root_is_not_known_and_never_quiet(monkeypatch):
    """Veto [ap:E62VJN] #2: open program missing from snapshot is reported `not known` in both per-program and fleet views."""
    import oc_claude_view

    monkeypatch.setattr(oc_claude_view, "conversation", lambda sid, **kw: {"messages": []})
    snap_without_new = {
        "error": None,
        "snapshot_timestamp": "2026-12-22T15:00:00Z",
        "nodes": {"root-p1": {"id": "root-p1", "name": f"{P} PROGRAM · Alpha", "note": "", "parent_id": None}},
        "wf": {
            "programs": {"root-p1": {"handle": P}},
            "identities": {"root-p1": {"handle": P, "program": P, "title": "Alpha"}},
            "nodes": {"root-p1": 1024},
        },
    }

    class OkRoom:
        def program(self, handle, *, live=False):
            return {"ok": True, "data": {"id": handle, "kind": "quick", "lead_state": {"seat_number": 1}}}

        def card(self, handle):
            return {"ok": False, "error": {"code": "not_found", "message": "none"}}

        def owed(self, **kw):
            return {"ok": True, "items": [], "has_more": False, "next_cursor": None}

        def running_sessions(self, **kw):
            return {"ok": True, "items": []}

        def sessions_overlapping(self, *a, **kw):
            return {"ok": True, "items": [], "has_more": False, "next_cursor": None}

        def manager_away(self):
            return {"ok": True, "data": {"mode": "not_holding"}}

    # Per-program: absent root -> not quiet.
    c_missing = O.build_program_cleanliness("[ap:IOQ2L4]", OkRoom(), [], now=NOW, snap=snap_without_new)
    assert c_missing["arrival"]["root_in_snapshot"] is False
    assert c_missing["quiet"] is False
    txt_prog = "\n".join(O._render_cleanliness(c_missing))
    assert "root not in snapshot" in txt_prog
    assert "Cleanliness signals: quiet" not in txt_prog

    # Fleet once-over: [ap:IOQ2L4] missing from snapshot -> prints `root not in snapshot (not known)`, never `all open programs quiet`.
    monkeypatch.setattr(O, "_snapshot_wfsize", lambda room: snap_without_new)
    fleet = O._build_fleet_cleanliness(OkRoom(), [{"id": P}, {"id": "[ap:IOQ2L4]"}], now=NOW)
    txt_fleet = "\n".join(O._render_fleet_cleanliness(fleet))
    assert "[ap:IOQ2L4]: root not in snapshot (not known)" in txt_fleet
    assert "all open programs quiet" not in txt_fleet


def test_cleanliness_event_windowing_and_full_transcript_recovery(monkeypatch):
    """Windowed cleanliness scan filters events by native time.created in [since, until), uses full transcript for recovery, and reports untimed tool messages as not known."""
    import oc_claude_view

    t0 = 1_797_900_000_000
    t1 = t0 + 4 * 3600 * 1000
    before = t0 - 60_000
    inside = t0 + 60_000
    after = t1 + 60_000

    def _msg(ts: int | None, tools: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "type": "assistant",
            "time": {"created": ts} if ts is not None else {},
            "content": tools,
        }

    def _search_tool(handle: str, *, offset: int | None = None, paginated: bool = False) -> dict[str, Any]:
        params: dict[str, Any] = {"node_handle": handle, "query": "foo"}
        if offset is not None:
            params["offset"] = offset
        return {
            "type": "tool",
            "name": "mcp_workflowy_node",
            "state": {
                "status": "completed",
                "input": {"verb": "search", "params": params},
                "content": [{"type": "text", "text": "PAGINATION ACTIVE" if paginated else "done"}],
            },
        }

    def _trunc_tool(path: str, target: str) -> dict[str, Any]:
        return {
            "type": "tool",
            "name": "mcp_workflowy_node",
            "state": {
                "status": "completed",
                "input": {"verb": "read", "params": {"node_handle": target}},
                "metadata": {"truncated": True, "outputPath": path, "stubTotalBytes": 50000},
                "content": [{"type": "text", "text": "truncated"}],
            },
        }

    def _err_tool(tool: str, text: str) -> dict[str, Any]:
        return {
            "type": "tool",
            "name": tool,
            "state": {"status": "error", "input": {"CommandLine": "x"}, "error": text},
        }

    def _reset_tool(handle: str) -> dict[str, Any]:
        return {
            "type": "tool",
            "name": "mcp_workflowy_node",
            "state": {
                "status": "error",
                "input": {"verb": "edit", "params": {"node_handle": handle}},
                "error": "ECONNRESET",
            },
        }

    # Long-running session spanning before, inside, and after [t0, t1).
    long_msgs = [
        # Before window: unpaged search, truncation, 2 errors (plus 2 inside must NOT combine into a 4x burst), write reset.
        _msg(before, [
            _search_tool("[ap:OLD001]", paginated=True),
            _trunc_tool("/tmp/old.txt", "[ap:OLD002]"),
            _err_tool("run_command", "split-burst err"),
            _err_tool("run_command", "split-burst err"),
            _reset_tool("[ap:OLD003]"),
        ]),
        # Inside window: 2 unrecovered searches (offset recovery tested in ses_rec), 1 unrecovered trunc, 1 recovered trunc,
        # 1 recovered write reset, 2 split-burst errors (must stay < 3), and 3x in-window burst.
        _msg(inside, [
            _search_tool("[ap:IN0001]", paginated=True),
            _search_tool("[ap:IN0002]", paginated=True),
            _trunc_tool("/tmp/in-unseen.txt", "[ap:IN0003]"),
            _trunc_tool("/tmp/in-read.txt", "[ap:IN0004]"),
            _reset_tool("[ap:IN0005]"),
            _err_tool("run_command", "split-burst err"),
            _err_tool("run_command", "split-burst err"),
            _err_tool("run_command", "in-window burst"),
            _err_tool("run_command", "in-window burst"),
            _err_tool("run_command", "in-window burst"),
        ]),
        # After window: recoveries for IN0004 and IN0005, plus new after-window events that must NOT be flagged.
        _msg(after, [
            {"type": "tool", "name": "read_file", "state": {"status": "completed", "input": {"Path": "/tmp/in-read.txt"}, "content": []}},
            {"type": "tool", "name": "mcp_workflowy_node", "state": {"status": "completed", "input": {"verb": "read", "params": {"node_handle": "[ap:IN0005]"}}, "content": []}},
            _search_tool("[ap:AFT001]", paginated=True),
            _trunc_tool("/tmp/after.txt", "[ap:AFT002]"),
            _err_tool("run_command", "after-window burst"),
            _err_tool("run_command", "after-window burst"),
            _err_tool("run_command", "after-window burst"),
        ]),
    ]
    # Separate session testing offset recovery across the window boundary (before/after t1).
    rec_search_msgs = [
        _msg(inside, [_search_tool("[ap:REC001]", paginated=True)]),
        _msg(after, [_search_tool("[ap:REC001]", offset=40, paginated=False)]),
    ]
    # Separate session with missing native timestamp under an active window -> reported in untimed, not guessed.
    untimed_msgs = [
        _msg(None, [_search_tool("[ap:NOTS01]", paginated=True)]),
    ]

    convs = {
        "cc-long": {"messages": long_msgs},
        "ses_rec": {"messages": rec_search_msgs},
        "agy-notime": {"messages": untimed_msgs},
    }
    monkeypatch.setattr(oc_claude_view, "conversation", lambda sid, **kw: convs[sid])

    agg = O._aggregate_session_scans(
        [
            {"id": "cc-long", "engine": "claude"},
            {"id": "ses_rec", "engine": "opencode"},
            {"id": "agy-notime", "engine": "antigravity"},
        ],
        room=object(),
        since_ms=t0,
        until_ms=t1,
    )
    # Only in-window unrecovered searches on cc-long (IN0001, IN0002); OLD001, AFT001, REC001 (recovered), and NOTS01 (untimed) excluded.
    assert sorted(u["target"] for u in agg["unpaged_searches"]) == ["[ap:IN0001]", "[ap:IN0002]"]
    # Only in-window unrecovered truncation (IN0003); OLD002, AFT002, and IN0004 (recovered after t1) excluded.
    assert [t["target"] for t in agg["read_truncations"]] == ["read [ap:IN0003]"]
    # Only in-window 3x burst; split-burst (2 before + 2 inside) and after-window burst excluded.
    assert [(b["error"], b["count"]) for b in agg["error_bursts"]] == [("in-window burst", 3)]
    # OLD003 (before) and IN0005 (recovered after t1) excluded.
    assert agg["unverified_write_resets"] == []
    # Untimed tool-bearing message is reported honestly as a coverage gap (not known).
    assert len(agg["untimed"]) == 1
    assert agg["untimed"][0]["sid"] == "agy-notime" and agg["untimed"][0]["messages"] == 1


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
