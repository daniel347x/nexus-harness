"""Unit 9 9a-2 tests for oc_optimizer.py on optimizer_passes and Room (F4 §3.14.5)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import oc_optimizer as O
from engine.alloc.schema import ensure as ensure_alloc
from engine.optimizer.schema import ensure as ensure_optimizer
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store

P = "[ap:OPT001]"
OTHER = "[ap:OPT002]"
SEALED = "[ap:OPT003]"
NOTES_AP = "[ap:NOTE01]"
HOT_AP = "[ap:HOT001]"
SOCK_AP = "[ap:SOCK01]"
NOW = 1_800_000_000.0
HOUR = 3600.0

LADDERS = {
    "wallclock_optimizers": {
        "preferred": ["sol61-xhigh", "opus55-xhigh"],
        "acceptable": ["sol61-max", "opus55-max"],
        "last_resort": ["neon-xhigh"],
    },
    "side_channel_veto": {
        "preferred": ["neon-xhigh"],
        "acceptable": ["opus55-xhigh"],
        "last_resort": [],
    },
}
FAMILIES = {"openai": "chatgpt", "anthropic": "claude", "antigravity": "neon"}


def _seed_session(tx: Any, sid: str, **cols: Any) -> None:
    values = {
        "id": sid,
        "engine": "opencode",
        "role": "worker",
        "program": P,
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        "started_at": NOW - 600.0,
        **cols,
    }
    tx.execute(
        f"INSERT INTO sessions ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


@pytest.fixture
def store(tmp_path: Path):
    with Store.open(tmp_path / "optimizer-cli.sqlite3") as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        with st.write("state") as tx:
            tx.execute(
                """INSERT INTO programs (id, kind, title, lifecycle, notes_ap, skyview, brief, project_map, excluded_families)
                   VALUES (?, 'full', '[ap:OPT001] PROGRAM · Alpha', 'open', ?, '[ap:SKY001]', '[ap:BRF001]', '[ap:MAP001]', '[]'),
                          (?, 'quick', '[ap:OPT002] ⚡ QUICK PROGRAM · Beta', 'open', '[ap:NOTE02]', NULL, '[ap:JOB002]', NULL, '[]'),
                          (?, 'full', '[ap:OPT003] PROGRAM · Gamma', 'sealed', '[ap:NOTE03]', NULL, NULL, NULL, '[]')""",
                (P, NOTES_AP, OTHER, SEALED),
            )
            _seed_session(tx, "ses_lead1111111111", role="conductor", seat=f"program:{P}", holds_seat=1)
            _seed_session(tx, "ses_mgr11111111111", program=None, role="manager", seat="role:primary", holds_seat=1, socket="[ap:MGRDK1]")
            _seed_session(tx, "ses_clock111111111", row=O.ROW)
            _seed_session(tx, "ses_worker11111111", row="IMPL.primary")
            _seed_session(tx, "ses_tower111111111", row=O.TOWER_ROW)
            _seed_session(tx, "ses_veto1111111111", row=O.VETO_ROW)
            _seed_session(tx, "ses_retired1111111", role="conductor", seat=f"program:{P}", holds_seat=0, row=None)
            _seed_session(tx, "ses_foreign1111111", program=OTHER, row=O.ROW)
        yield st


@pytest.fixture
def agents_dir(tmp_path: Path) -> Path:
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


@pytest.fixture
def start_seams(tmp_path: Path, agents_dir: Path, monkeypatch):
    import oc_seat_posture as posture

    seen: dict[str, Any] = {}
    monkeypatch.setattr(posture, "AGENTS", agents_dir)
    monkeypatch.setattr(posture, "read_ladders", lambda: (LADDERS, "engine.sqlite3"))
    monkeypatch.setattr(posture, "read_bands", lambda: ({"chatgpt": "hot", "claude": "cold", "neon": "cold"}, "12:00 UTC", None))
    monkeypatch.setattr(posture, "call_families", lambda: dict(FAMILIES))
    monkeypatch.setattr(posture, "neon_gate_closed", lambda: None)

    def fake_digest(program, since=None, until=None, out=None, use_cache=True, *, room=None):
        seen["digest_since"] = since
        return tmp_path / "digest.md", {"window": {"since": int((NOW - 3 * HOUR) * 1000)}}

    def fake_write_socket(parent, name, content, tags=("prog-recon",)):
        seen.update(parent=parent, name=name, content=content, tags=tags)
        return SOCK_AP

    def fake_start_seat(agent, socket, program, *, row=O.ROW):
        seen.update(agent=agent, socket=socket, program=program, row=row)
        return "ses_newpass1111111", "ok", 0

    monkeypatch.setattr(O, "digest", fake_digest)
    monkeypatch.setattr(O, "write_socket", fake_write_socket)
    monkeypatch.setattr(O, "start_seat", fake_start_seat)
    return seen


def test_done_skip_release_write_rows(store: Store, capsys):
    """Locked §16:370: done, skip, skip --clear, and release each append one row in optimizer_passes."""
    room = Room.over(store)
    pass_env = {"OPENCODE_SESSION_ID": "ses_clock111111111"}
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}

    # Unseated clock pass calls done with no --session -> records session = caller id.
    assert O.cmd_done(P, HOT_AP, "3h", None, store=store, env=pass_env, now=NOW) == 0
    assert "pass done recorded" in capsys.readouterr().out

    # Holder records skip (future time) and skip --clear.
    assert O.cmd_skip(P, "4h", "waiting for external cutover", False, store=store, env=lead_env, now=NOW + 10) == 0
    assert "skip recorded" in capsys.readouterr().out
    assert O.cmd_skip(P, None, None, True, store=store, env=lead_env, now=NOW + 20) == 0
    assert "skip cleared" in capsys.readouterr().out

    # Holder records skip --until done (skip_until NULL).
    assert O.cmd_skip(P, "done", "short program", False, store=store, env=lead_env, now=NOW + 30) == 0
    assert "until the program is done" in capsys.readouterr().out

    # Holder records release naming the clock pass session.
    assert O.cmd_release(P, "ses_clock111111111", "stuck pass", store=store, env=lead_env, now=NOW + 40) == 0
    assert "released" in capsys.readouterr().out

    # Holder records done --next none with reason (session stays null when holder calls done).
    assert O.cmd_done(P, HOT_AP, "none", "nothing more to cut", store=store, env=lead_env, now=NOW + 50) == 0
    assert "next none" in capsys.readouterr().out

    rows = room.optimizer_passes(P)["items"]
    assert [r["kind"] for r in rows] == ["done", "release", "skip", "skip_clear", "skip", "done"]
    oldest_done = rows[-1]
    assert oldest_done["session"] == "ses_clock111111111"
    assert oldest_done["by"] == "ses_clock111111111"
    assert oldest_done["hot_list"] == HOT_AP
    assert oldest_done["next_at"] == NOW + 3 * HOUR

    newest_done = rows[0]
    assert newest_done["session"] is None
    assert newest_done["by"] == "ses_lead1111111111"
    assert newest_done["next_at"] is None
    assert newest_done["why"] == "nothing more to cut"

    rel = rows[1]
    assert rel["session"] == "ses_clock111111111"
    assert rel["by"] == "ses_lead1111111111"
    assert rel["why"] == "stuck pass"

    skip_done = rows[2]
    assert skip_done["skip_until"] is None and skip_done["why"] == "short program"


def test_status_reads_rows_and_room_only(store: Store, capsys):
    """Locked §16:370: status reads only Room and optimizer_passes rows; next_at passed is display-only."""
    pass_env = {"OPENCODE_SESSION_ID": "ses_clock111111111"}
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}

    assert O.cmd_done(P, HOT_AP, "2h", None, store=store, env=pass_env, now=NOW - 4 * HOUR) == 0
    assert O.cmd_skip(P, "4h", "pausing passes", False, store=store, env=lead_env, now=NOW - 3 * HOUR) == 0
    capsys.readouterr()

    # Open-programs status omits sealed program Gamma by default and shows Alpha + Beta.
    assert O.cmd_status(None, as_json=True, store=store, now=NOW) == 0
    payload = json.loads(capsys.readouterr().out)
    by_prog = {r["program"]: r for r in payload["programs"]}
    assert set(by_prog) == {P, OTHER}
    alpha = by_prog[P]
    assert alpha["last_done"]["session"] == "ses_clock111111111"
    assert alpha["last_done"]["hot_list"] == HOT_AP
    assert alpha["next_at_passed"] is True  # declared next_at (NOW - 2h) passed; display only
    assert alpha["last_skip"]["kind"] == "skip"
    assert [s["id"] for s in alpha["open_clock_passes"]] == ["ses_clock111111111"]
    assert [s["id"] for s in alpha["open_towers"]] == ["ses_tower111111111"]
    assert [s["id"] for s in alpha["open_vetoes"]] == ["ses_veto1111111111"]
    assert alpha["recent_releases"] == []

    # Text render displays passed next_at as display only, open clock pass, skip, open towers/vetoes.
    assert O.cmd_status(P, as_json=False, store=store, now=NOW) == 0
    out = capsys.readouterr().out
    assert "display only" in out
    assert "ses_clock111111111" in out
    assert "ses_tower111111111" in out
    assert "ses_veto1111111111" in out

    # --all includes sealed program Gamma.
    assert O.cmd_status(None, as_json=True, show_all=True, store=store, now=NOW) == 0
    all_progs = {r["program"] for r in json.loads(capsys.readouterr().out)["programs"]}
    assert all_progs == {P, OTHER, SEALED}


def test_start_slot_refusal_and_released_pass_does_not_block(store: Store, start_seams, capsys):
    """Open ANALYST.wallclock pass blocks clock start (exit 2); releasing it unblocks; Towers/vetoes never block."""
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}

    # Open unreleased clock pass ses_clock111111111 blocks clock start with exit 2.
    assert O.cmd_start(P, mode="clock", store=store, env=lead_env, now=NOW) == 2
    out = capsys.readouterr().out
    assert "ses_clock111111111" in out and "content" not in start_seams

    # Tower and veto starts are never blocked by an open clock pass.
    assert O.cmd_start(P, mode="tower", store=store, env=lead_env, now=NOW) == 0
    assert start_seams["row"] == O.TOWER_ROW and start_seams["parent"] == NOTES_AP
    start_seams.clear()
    capsys.readouterr()

    # Releasing ses_clock111111111 frees the slot even while ses_tower111111111 and ses_veto1111111111 stay open.
    assert O.cmd_release(P, "ses_clock111111111", "cannot settle", store=store, env=lead_env, now=NOW) == 0
    capsys.readouterr()

    assert O.cmd_start(P, mode="clock", store=store, env=lead_env, now=NOW + 10) == 0
    assert start_seams["row"] == O.ROW
    assert start_seams["parent"] == NOTES_AP
    assert "oc.sh card --done --covers M-‹n› --close" in start_seams["content"]


def test_start_records_skip_clear_over_active_skip(store: Store, start_seams, capsys):
    """Starting a clock pass over an active skip records skip_clear before launching."""
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    room = Room.over(store)

    # Free the seeded clock pass first, and record an active skip.
    assert O.cmd_release(P, "ses_clock111111111", "free slot", store=store, env=lead_env, now=NOW) == 0
    assert O.cmd_skip(P, "4h", "temporary skip", False, store=store, env=lead_env, now=NOW + 1) == 0
    capsys.readouterr()

    assert O.cmd_start(P, mode="clock", store=store, env=lead_env, now=NOW + 10) == 0
    summary = room.optimizer_program_summary(P)["data"]
    assert summary["last_skip"]["kind"] == "skip_clear"
    assert summary["last_skip"]["by"] == "ses_lead1111111111"


def test_start_requires_holder_and_working_notes_or_explicit_socket(store: Store, start_seams, capsys):
    """Non-holders are refused no_authority; missing notes_ap refuses working_notes_not_recorded unless --socket given."""
    worker_env = {"OPENCODE_SESSION_ID": "ses_worker11111111"}
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr11111111111"}

    assert O.cmd_start(P, mode="tower", store=store, env=worker_env, now=NOW) == 2
    assert "no_authority" in capsys.readouterr().out

    # Clear notes_ap on P; start without --socket refuses working_notes_not_recorded.
    with store.write("state") as tx:
        tx.execute("UPDATE programs SET notes_ap = NULL WHERE id = ?", (P,))
    assert O.cmd_start(P, mode="tower", store=store, env=mgr_env, now=NOW) == 2
    assert "working_notes_not_recorded" in capsys.readouterr().out

    # Explicit --socket overrides absent notes_ap; role:primary holder is admitted.
    assert O.cmd_start(P, mode="tower", socket_parent="[ap:EXP001]", store=store, env=mgr_env, now=NOW) == 0
    assert start_seams["parent"] == "[ap:EXP001]"


def test_resume_and_release_refuse_wrong_program_or_row(store: Store, start_seams, capsys):
    """resume and release validate session program and row strictly through Room / record_pass_event."""
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    room = Room.over(store)

    # release refuses wrong program and wrong row (Tower / worker).
    assert O.cmd_release(P, "ses_foreign1111111", "wrong prog", store=store, env=lead_env, now=NOW) == 2
    assert "wrong_program" in capsys.readouterr().out
    assert O.cmd_release(P, "ses_tower111111111", "not clock", store=store, env=lead_env, now=NOW) == 2
    assert "wrong_row" in capsys.readouterr().out
    assert O.cmd_release(P, "ses_worker11111111", "not clock", store=store, env=lead_env, now=NOW) == 2
    assert "wrong_row" in capsys.readouterr().out

    # resume refuses clock mode, wrong program, wrong row, and missing session.
    assert O.cmd_resume(P, "ses_clock111111111", mode="clock", store=store, env=lead_env, now=NOW) == 2
    capsys.readouterr()
    assert O.cmd_resume(P, "ses_foreign1111111", mode="tower", store=store, env=lead_env, now=NOW) == 2
    assert "wrong_program" in capsys.readouterr().out
    assert O.cmd_resume(P, "ses_clock111111111", mode="tower", store=store, env=lead_env, now=NOW) == 2
    assert "wrong_row" in capsys.readouterr().out
    assert O.cmd_resume(P, "ses_tower111111111", mode="veto", note="rev 2", store=store, env=lead_env, now=NOW) == 2
    assert "wrong_row" in capsys.readouterr().out
    assert O.cmd_resume(P, "ses_missing1111111", mode="tower", store=store, env=lead_env, now=NOW) == 2
    assert "not_found" in capsys.readouterr().out

    # Valid warm resume of open Tower sends Core Mail steer with record=socket.
    assert O.cmd_resume(P, "ses_tower111111111", mode="tower", note="rev 3", store=store, env=lead_env, now=NOW) == 0
    out = capsys.readouterr().out
    assert "resumed warm: ses_tower111111111" in out
    msgs = room.messages(to="ses_tower111111111", state="waiting")["items"]
    assert len(msgs) == 1
    assert msgs[0]["kind"] == "steer"
    assert msgs[0]["record"] == SOCK_AP
    assert msgs[0]["sender"] == "ses_lead1111111111"


def test_done_refusal_prints_code_and_exits_nonzero(store: Store, capsys):
    """Unauthorized callers (worker, Tower, veto, retired Conductor) fail with printed code and non-zero exit."""
    for sid in ("ses_worker11111111", "ses_tower111111111", "ses_veto1111111111", "ses_retired1111111"):
        rc = O.cmd_done(P, HOT_AP, "3h", None, store=store, env={"OPENCODE_SESSION_ID": sid}, now=NOW)
        assert rc != 0
        assert "no_authority" in capsys.readouterr().out
    assert Room.over(store).optimizer_passes(P)["items"] == []
