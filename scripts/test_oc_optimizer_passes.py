"""Unit 9 9a-2 tests for oc_optimizer.py on optimizer_passes and Room (F4 §3.14.5)."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

import oc_optimizer as O
from engine import identity
from engine.alloc.schema import ensure as ensure_alloc
from engine.login.schema import ensure as ensure_login
from engine.neon_gate.schema import ensure as ensure_neon_gate
from engine.operations.schema import ensure as ensure_operations
from engine.optimizer.schema import ensure as ensure_optimizer
from engine.purge.schema import ensure as ensure_purge
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store
from engine.supervision.schema import ensure as ensure_supervision

ROOT = Path(__file__).resolve().parent.parent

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


def _seed_ladders(tx: Any) -> None:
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
           ('global:*:wallclock_optimizers', 'preferred', 0, 'quick-sol61-xhigh', 'openai/gpt-6.1', 'xhigh', '', 'chatgpt', 0),
           ('global:*:wallclock_optimizers', 'preferred', 1, 'quick-opus55-xhigh', 'anthropic/claude-opus-5-5', 'xhigh', '', 'claude', 0),
           ('global:*:wallclock_optimizers', 'last_resort', 0, 'quick-neon-xhigh', 'antigravity/gemini-4-neon', 'xhigh', '', 'neon', 0),
           ('global:*:side_channel_veto', 'preferred', 0, 'quick-neon-xhigh', 'antigravity/gemini-4-neon', 'xhigh', '', 'neon', 0),
           ('global:*:side_channel_veto', 'acceptable', 0, 'quick-opus55-xhigh', 'anthropic/claude-opus-5-5', 'xhigh', '', 'claude', 0)"""
    )


@pytest.fixture
def store(tmp_path: Path):
    with Store.open(tmp_path / "optimizer-cli.sqlite3", create=True) as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        ensure_purge(st)
        ensure_supervision(st)
        ensure_operations(st)
        ensure_login(st)
        ensure_neon_gate(st)
        with st.write("alloc") as tx:
            _seed_ladders(tx)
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
def start_seams(tmp_path: Path, monkeypatch):
    seen: dict[str, Any] = {}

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


@pytest.mark.parametrize("branch", ["refusal", "dry_run", "clock", "tower", "veto", "resume"])
def test_completion_hints_do_not_teach_retired_seat_wait(store: Store, start_seams, capsys, branch):
    """Every completion hint names the ring template and the missing first-input fact."""
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    if branch == "resume":
        rc = O.cmd_resume(
            P, "ses_tower111111111", mode="tower", note="rev 3",
            store=store, env=lead_env, now=NOW,
        )
    else:
        if branch == "clock":
            assert O.cmd_release(
                P, "ses_clock111111111", "free slot",
                store=store, env=lead_env, now=NOW,
            ) == 0
            capsys.readouterr()
        mode = "clock" if branch in ("refusal", "clock") else "veto" if branch == "dry_run" else branch
        rc = O.cmd_start(
            P, mode=mode, note="draft [ap:SPEC01] rev 1",
            dry_run=branch == "dry_run", store=store, env=lead_env, now=NOW,
        )

    out = capsys.readouterr().out
    assert rc == (2 if branch == "refusal" else 0)
    assert "oc_seat.sh wait" not in out
    assert "exit 2 = still running" not in out
    assert "start the same wait again" not in out
    assert "Template only (not runnable): oc.sh ring --on M-‹first-input›" in out
    assert "actual first-input M-number is required" in out
    assert "this producer does not supply it" in out
    if branch in ("refusal", "dry_run"):
        assert "no input was created" in out
        assert "content" not in start_seams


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


# ------------------------------------------------------------------------------ C2: once-over (job:oc-optimizer)


def _attest_unit(tmp_path: Path, monkeypatch, *, unit: str) -> None:
    """Point engine.identity at a tmp_path copy of config/field_ownership.toml and a synthetic systemd cgroup."""
    cfg = tmp_path / "field_ownership.toml"
    shutil.copyfile(ROOT / "config/field_ownership.toml", cfg)
    cg = tmp_path / "cgroup"
    cg.write_text(f"0::/system.slice/{unit}\n", encoding="utf-8")
    ns = tmp_path / "ns_cgroup"
    if not ns.exists():
        os.symlink(identity.INIT_CGROUP_NS, ns)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def test_once_over_under_one_hour_exits_zero(store: Store, capsys):
    """Branch 1: an open once-over session under 1 hour exits 0 without closing or starting another."""
    with store.write("state") as tx:
        _seed_session(
            tx,
            "ses_onceover111111",
            program=None,
            row=O.ROW,
            started_by_job=O.ONCE_OVER_JOB,
            close_on_done=1,
            started_at=NOW - 1800.0,
        )
    called: list[str] = []
    rc = O.cmd_once_over(
        store=store,
        now=NOW,
        write=lambda *a: called.append("write") or SOCK_AP,
        quick_start=lambda *a, **kw: called.append("start") or 0,
        close_engine=lambda *a, **kw: called.append("close"),
    )
    assert rc == 0
    assert called == []
    assert "already running: ses_onceover111111" in capsys.readouterr().out
    assert Room.over(store).session("ses_onceover111111", live=False)["data"]["close_requested_at"] is None


def test_once_over_past_one_hour_closes_and_sends_act2_notice(
    store: Store, tmp_path: Path, monkeypatch, capsys
):
    """Branch 2: an open once-over >= 1 hour closes via listed-job close + sends one act-2 notice to role:primary."""
    _attest_unit(tmp_path, monkeypatch, unit="oc-optimizer.service")
    with store.write("state") as tx:
        _seed_session(
            tx,
            "ses_onceover222222",
            program=None,
            row=O.ROW,
            started_by_job=O.ONCE_OVER_JOB,
            close_on_done=1,
            started_at=NOW - 3700.0,
        )
    closed: list[tuple[str, str, int | None]] = []
    rc = O.cmd_once_over(
        store=store,
        now=NOW,
        env={},
        close_engine=lambda _st, sid, eng, *, generation: closed.append((sid, eng, generation)),
    )
    assert rc == 0
    assert closed == [("ses_onceover222222", "opencode", None)]
    out = capsys.readouterr().out
    assert "optimizer-timed-out:ses_onceover222222" in out

    room = Room.over(store)
    sess = room.session("ses_onceover222222", live=False)["data"]
    assert sess["close_requested_by"] == O.ONCE_OVER_JOB
    assert sess["close_requested_at"] == NOW

    msgs = room.messages(to="role:primary", state="waiting")["items"]
    assert len(msgs) == 1
    assert msgs[0]["kind"] == "notice"
    assert msgs[0]["sender"] == O.ONCE_OVER_JOB
    assert msgs[0]["key"] == "optimizer-timed-out:ses_onceover222222"


def test_once_over_refused_close_exits_nonzero_without_notice(
    store: Store, tmp_path: Path, monkeypatch, capsys
):
    """A refused listed-job close prints its refusal code, exits non-zero, and sends no notice."""
    _attest_unit(tmp_path, monkeypatch, unit="oc-boom.service")  # listed actor lacking 'close' act
    with store.write("state") as tx:
        _seed_session(
            tx,
            "ses_onceover333333",
            program=None,
            row=O.ROW,
            started_by_job=O.ONCE_OVER_JOB,
            close_on_done=1,
            started_at=NOW - 4000.0,
        )
    closed: list[str] = []
    rc = O.cmd_once_over(
        store=store,
        now=NOW,
        env={},
        close_engine=lambda _st, sid, _eng, **_kw: closed.append(sid),
    )
    assert rc != 0
    assert "act_not_listed" in capsys.readouterr().out
    assert closed == []
    assert Room.over(store).messages(to="role:primary", state="waiting")["items"] == []


@pytest.mark.parametrize(
    "engine,sid,generation,expected_call",
    [
        (
            "claude",
            "cc-11111111-2222-4333-8444-555555555555",
            7,
            ("close_session", {"session_id": "cc-11111111-2222-4333-8444-555555555555", "generation": 7}),
        ),
        (
            "antigravity",
            "agy-11111111-2222-4333-8444-555555555555",
            11,
            ("antigravity", {"operation": "close", "session_id": "agy-11111111-2222-4333-8444-555555555555", "generation": 11}),
        ),
    ],
)
def test_once_over_overdue_claude_and_antigravity_close_with_exact_generation(
    store: Store, tmp_path: Path, monkeypatch, capsys, engine, sid, generation, expected_call
):
    """Wave-15 close-verb contract ([ap:A38GSN]): close_session for claude and antigravity(operation='close')
    for antigravity, each receiving the exact non-1 generation read inside the request_close write tx."""
    _attest_unit(tmp_path, monkeypatch, unit="oc-optimizer.service")
    with store.write("state") as tx:
        _seed_session(
            tx,
            sid,
            engine=engine,
            generation=generation,
            program=None,
            row=O.ROW,
            started_by_job=O.ONCE_OVER_JOB,
            close_on_done=1,
            started_at=NOW - 3700.0,
        )
    host_calls: list[tuple[str, dict[str, Any]]] = []

    class FakeHost:
        def call(self, method: str, **params: Any):
            host_calls.append((method, params))
            return {"ok": True}

    rc = O.cmd_once_over(store=store, now=NOW, env={}, host=FakeHost())
    assert rc == 0
    assert host_calls == [expected_call]
    capsys.readouterr()


def test_stop_closed_session_refuses_unknown_engine_and_missing_generation(store: Store):
    with pytest.raises(ValueError, match="unsupported_engine"):
        O._stop_closed_session(store, "ses_clock111111111", "bogus", generation=2)
    with pytest.raises(ValueError, match="generation_not_recorded"):
        O._stop_closed_session(store, "ses_clock111111111", "claude", generation=None)
    with pytest.raises(ValueError, match="generation_not_recorded"):
        O._stop_closed_session(store, "ses_clock111111111", "antigravity", generation=None)


def test_once_over_skips_fewer_than_two_open_programs(store: Store, capsys):
    """Branch 3 guard: fewer than 2 open programs in Room skips without writing or starting."""
    with store.write("state") as tx:
        tx.execute("UPDATE programs SET lifecycle = 'sealed' WHERE id = ?", (OTHER,))
    called: list[str] = []
    rc = O.cmd_once_over(
        store=store,
        now=NOW,
        write=lambda *a: called.append("write") or SOCK_AP,
        quick_start=lambda *a, **kw: called.append("start") or 0,
    )
    assert rc == 0
    assert called == []
    assert "1 open program(s)" in capsys.readouterr().out


def test_once_over_refuses_when_primary_socket_not_recorded(store: Store, capsys):
    """Missing role:primary holder or null recorded socket refuses primary_socket_not_recorded."""
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET socket = NULL WHERE id = 'ses_mgr11111111111'")
    called: list[str] = []
    rc = O.cmd_once_over(
        store=store,
        now=NOW,
        write=lambda *a: called.append("write") or SOCK_AP,
        quick_start=lambda *a, **kw: called.append("start") or 0,
    )
    assert rc != 0
    assert "primary_socket_not_recorded" in capsys.readouterr().out
    assert called == []

    # Also refuses when role:primary has no holder at all.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'ses_mgr11111111111'")
    rc2 = O.cmd_once_over(
        store=store,
        now=NOW,
        write=lambda *a: called.append("write") or SOCK_AP,
        quick_start=lambda *a, **kw: called.append("start") or 0,
    )
    assert rc2 != 0
    assert "primary_socket_not_recorded" in capsys.readouterr().out
    assert called == []


def test_once_over_starts_in_process_via_attested_cmd_quick(
    store: Store, tmp_path: Path, monkeypatch, capsys
):
    """Branch 3 start: captures socket beneath role:primary's socket and launches in-process via attested cmd_quick."""
    import oc_client
    import oc_seat_posture

    _attest_unit(tmp_path, monkeypatch, unit="oc-optimizer.service")

    captured: dict[str, Any] = {}

    def fake_write(parent, title, content, tags=()):
        captured.update(parent=parent, title=title, content=content, tags=tags)
        return SOCK_AP

    # Exercise the real in-process oc_seat.cmd_quick(..., attested_job_start=True) path.
    monkeypatch.setattr(
        oc_seat_posture,
        "choose_seat",
        lambda role, program, agent, model, variant, neon_allowed, *args, **kw: oc_seat_posture.SeatChoice(
            agent=agent or "quick-sol61-xhigh",
            model=model or "openai/gpt-6.1",
            variant=variant or "xhigh",
            pool="chatgpt",
            pool_read=None,
            passed_over=(),
            ladder=kw.get("ladder"),
            rung="preferred:0" if kw.get("ladder") else None,
        ),
    )
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": "ses_newonceover111"})
    catalog = {
        "models": {
            "openai/gpt-6.1": {"family": "chatgpt"},
            "anthropic/claude-opus-5-5": {"family": "claude"},
            "antigravity/gemini-4-neon": {"family": "neon"},
        },
        "ladders": {},
        "rules": {},
    }

    rc = O.cmd_once_over(
        store=store,
        now=NOW,
        env={},
        write=fake_write,
        catalog=catalog,
    )
    assert rc == 0
    assert captured["parent"] == "[ap:MGRDK1]"
    assert "The wall-clock once-over across programs" in captured["content"]
    assert P in captured["content"] and OTHER in captured["content"] and SEALED not in captured["content"]
    assert "oc.sh card --done --covers M-‹n› --close" in captured["content"]
    assert "once-over started" in capsys.readouterr().out

    room = Room.over(store)
    created = room.session("ses_newonceover111", live=False)["data"]
    assert created["started_by_job"] == O.ONCE_OVER_JOB
    assert created["parent"] is None
    assert created["close_on_done"] == 1
    assert created["socket"] == SOCK_AP
    m1s = room.messages(to="ses_newonceover111", state="waiting")["items"]
    assert len(m1s) == 1
    assert m1s[0]["sender"] == O.ONCE_OVER_JOB
    assert m1s[0]["record"] == SOCK_AP


def test_production_birth_opencode_and_neon_optimizer_rows_satisfy_status_resume_and_done(
    store: Store, start_seams, tmp_path: Path, monkeypatch, capsys
):
    """Stage 2: real production-born OpenCode & Neon optimizer seats (zero SQL row seeding) satisfy status/resume/done while null rows refuse."""
    import hashlib
    import oc_backend
    import oc_client
    import oc_seat
    from engine import state as state_pkg
    from engine.neon_gate import set_gate as set_neon_gate
    from engine.state import StateRefused, sessions as state_sessions

    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    mgr_env = {"OPENCODE_SESSION_ID": "ses_mgr11111111111"}
    room = Room.over(store)
    set_neon_gate(store, state="open", expected_version=0, caller="ses_mgr11111111111", env=mgr_env, now=NOW - 10.0)

    # Fresh open program with zero pre-seeded optimizer sessions so status/resume/done see ONLY real production births.
    p_prod = "[ap:OPTPRD]"
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, lifecycle, notes_ap, skyview, brief, project_map, excluded_families)
               VALUES (?, 'full', '[ap:OPTPRD] PROGRAM · ProdBirth', 'open', '[ap:NOTEPR]', '[ap:SKYPR1]', '[ap:BRFPR1]', '[ap:MAPPR1]', '[]')""",
            (p_prod,),
        )
        _seed_session(tx, "ses_lead_prod1111", program=p_prod, role="conductor", seat=f"program:{p_prod}", holds_seat=1)

    prod_lead_env = {"OPENCODE_SESSION_ID": "ses_lead_prod1111"}
    catalog = oc_seat.load_provider_catalog()
    run_dir = tmp_path / "neon-runs"
    cwd = tmp_path / "neon-cwd"
    run_dir.mkdir()
    cwd.mkdir()

    # Minimal HostConnection test double that invokes real state_sessions.start + production F1 X1 (zero SQL row seeding).
    class _NeonStartHost:
        def __init__(self) -> None:
            self._n = 0

        def call(self, method: str, **params: Any) -> dict[str, Any]:
            assert method == "antigravity" and params.get("operation") == "launch"
            self._n += 1
            sid = f"agy-11111111-1111-1111-1111-11111111111{self._n}"
            core_row = {
                "id": sid,
                "engine": "antigravity",
                "program": params.get("program"),
                "program_kind": "program",
                "socket": params.get("socket_handle"),
                "parent": params.get("parent"),
                "role": params.get("role") or "worker",
                "requested_model": params.get("model"),
                "generation": 1,
                "boot_id": "boot-opt",
                "binding_sha256": hashlib.sha256(f"bind-{sid}".encode()).hexdigest(),
                "run_dir": str(run_dir),
                "cwd": str(params.get("cwd") or cwd),
                "effort": params.get("effort") or "xhigh",
                "close_on_done": params.get("close_on_done", 1),
            }
            with store.write(state_pkg.start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=core_row,
                    caller_check=params.get("caller_check"),
                    start_args=params.get("start_args"),
                    catalog=catalog,
                    now=NOW - 5.0 + self._n,
                )
            return {"session": sid}

    neon_host = _NeonStartHost()
    oc_ids = iter(["ses_prodocclock01", "ses_prodoctower01", "ses_prodocveto01", "ses_prodocnull01"])
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": next(oc_ids)}))

    def birth_oc(row_val: str | None, key: str) -> str:
        res = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program=p_prod,
            socket=f"[ap:SK{key[-4:].upper()}]", body=f"work {key}", m1_key=key,
            requested_model="openai/gpt-6.1-sol", row=row_val,
            no_wait=True, env=prod_lead_env, catalog=catalog,
        )
        return res["session"]

    def birth_neon(row_val: str | None, key: str) -> str:
        res = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="antigravity", role="worker", program=p_prod,
            socket=f"[ap:SN{key[-4:].upper()}]", body=f"work {key}", m1_key=key,
            model="antigravity/gemini-4-neon", requested_model="antigravity/gemini-4-neon",
            variant="xhigh", cwd=str(cwd), row=row_val,
            no_wait=True, env=prod_lead_env, catalog=catalog, host=neon_host,
        )
        return res["session"]

    oc_clock = birth_oc(O.ROW, "prod:oc:clk1")
    oc_tower = birth_oc(O.TOWER_ROW, "prod:oc:twr1")
    oc_veto = birth_oc(O.VETO_ROW, "prod:oc:vto1")
    oc_null = birth_oc(None, "prod:oc:nul1")

    ne_clock = birth_neon(O.ROW, "prod:ne:clk2")
    ne_tower = birth_neon(O.TOWER_ROW, "prod:ne:twr2")
    ne_veto = birth_neon(O.VETO_ROW, "prod:ne:vto2")
    ne_null = birth_neon(None, "prod:ne:nul2")

    # 1. program_status sees every newly born OpenCode and Neon optimizer seat and excludes honest NULL births.
    st = O.program_status(p_prod, NOW, room=room)
    open_clock_ids = [s["id"] for s in st["open_clock_passes"]]
    open_tower_ids = [s["id"] for s in st["open_towers"]]
    open_veto_ids = [s["id"] for s in st["open_vetoes"]]
    assert sorted(open_clock_ids) == sorted([oc_clock, ne_clock])
    assert sorted(open_tower_ids) == sorted([oc_tower, ne_tower])
    assert sorted(open_veto_ids) == sorted([oc_veto, ne_veto])
    assert oc_null not in open_clock_ids + open_tower_ids + open_veto_ids
    assert ne_null not in open_clock_ids + open_tower_ids + open_veto_ids

    # 2. Warm cmd_resume succeeds on real newly born OpenCode & Neon Tower/veto seats, and still refuses honest NULL births.
    for sid, mode in ((oc_tower, "tower"), (ne_tower, "tower"), (oc_veto, "veto"), (ne_veto, "veto")):
        capsys.readouterr()
        assert O.cmd_resume(p_prod, sid, mode=mode, note="rev 2", store=store, env=prod_lead_env, now=NOW) == 0
        assert f"resumed warm: {sid}" in capsys.readouterr().out

    for null_sid in (oc_null, ne_null):
        capsys.readouterr()
        assert O.cmd_resume(p_prod, null_sid, mode="tower", store=store, env=prod_lead_env, now=NOW) == 2
        assert "wrong_row" in capsys.readouterr().out

    # 3. Unseated newly born OpenCode & Neon ANALYST.wallclock seats satisfy cmd_done / record_pass_event; NULL births refuse no_authority.
    capsys.readouterr()
    assert O.cmd_done(p_prod, HOT_AP, "3h", None, store=store, env={"OPENCODE_SESSION_ID": oc_clock}, now=NOW) == 0
    assert "pass done recorded" in capsys.readouterr().out

    ne_clock_env = {
        "AGY_CONTEXT_EXECUTION_ID": ne_clock,
        "AGY_CONTEXT_GENERATION": "1",
        "AGY_CONTEXT_BINDING": f"bind-{ne_clock}",
    }
    capsys.readouterr()
    assert O.cmd_done(p_prod, HOT_AP, "4h", None, store=store, env=ne_clock_env, now=NOW + 1) == 0
    assert "pass done recorded" in capsys.readouterr().out

    capsys.readouterr()
    assert O.cmd_done(p_prod, HOT_AP, "3h", None, store=store, env={"OPENCODE_SESSION_ID": oc_null}, now=NOW + 2) != 0
    assert "no_authority" in capsys.readouterr().out

    ne_null_env = {
        "AGY_CONTEXT_EXECUTION_ID": ne_null,
        "AGY_CONTEXT_GENERATION": "1",
        "AGY_CONTEXT_BINDING": f"bind-{ne_null}",
    }
    capsys.readouterr()
    assert O.cmd_done(p_prod, HOT_AP, "3h", None, store=store, env=ne_null_env, now=NOW + 3) != 0
    assert "no_authority" in capsys.readouterr().out

    recorded = room.optimizer_passes(p_prod)["items"]
    assert [r["session"] for r in recorded] == [ne_clock, oc_clock]
