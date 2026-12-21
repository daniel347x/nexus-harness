"""Unit 9 9a-2 tests for oc_optimizer.py on optimizer_passes and Room (F4 §3.14.5)."""
from __future__ import annotations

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
from engine.alloc import Allocator
from engine.alloc.schema import ensure as ensure_alloc
from engine.desk.schema import ensure as ensure_desk
from engine.login.schema import ensure as ensure_login
from engine.neon_gate import require_open as real_require_open, set_gate as set_neon_gate
from engine.neon_gate.schema import ensure as ensure_neon_gate
from engine.operations.schema import ensure as ensure_operations
from engine.optimizer.schema import ensure as ensure_optimizer
from engine.prog import cards as prog_cards
from engine.purge.schema import ensure as ensure_purge
from engine.refusals.schema import ensure as ensure_refusals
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
        "live_state": "running",
        "last_activity_at": NOW - 600.0,
        **cols,
    }
    tx.execute(
        f"INSERT INTO sessions ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


def _commission_ladders_via_allocator(st: Store, *, mgr_env: dict[str, str]) -> None:
    alloc = Allocator(st)
    alloc.create_ladder(
        ladder_id="global:*:wallclock_optimizers",
        scope_kind="global",
        scope_key="*",
        ladder_name="wallclock_optimizers",
        roles_json=[],
        enabled=1,
        rungs=[
            {"tier": "preferred", "ordinal": 0, "agent": "sol61-xhigh"},
            {"tier": "preferred", "ordinal": 1, "agent": "opus55-xhigh"},
            {"tier": "acceptable", "ordinal": 0, "agent": "sol61-max"},
            {"tier": "acceptable", "ordinal": 1, "agent": "opus55-max"},
            {"tier": "last_resort", "ordinal": 0, "agent": "neon-xhigh"},
        ],
        env=mgr_env,
    )
    alloc.create_ladder(
        ladder_id="global:*:side_channel_veto",
        scope_kind="global",
        scope_key="*",
        ladder_name="side_channel_veto",
        roles_json=[],
        enabled=1,
        rungs=[
            {"tier": "preferred", "ordinal": 0, "agent": "neon-xhigh"},
            {"tier": "acceptable", "ordinal": 0, "agent": "opus55-xhigh"},
        ],
        env=mgr_env,
    )


@pytest.fixture
def store(tmp_path: Path):
    with Store.open(tmp_path / "optimizer-cli.sqlite3", create=True) as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        ensure_desk(st)
        prog_cards.ensure(st)
        ensure_purge(st)
        ensure_supervision(st)
        ensure_operations(st)
        ensure_login(st)
        ensure_neon_gate(st)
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
        _commission_ladders_via_allocator(st, mgr_env={"OPENCODE_SESSION_ID": "ses_mgr11111111111"})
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

    def fake_start_seat(agent, socket, program, *, row=O.ROW, ladder=None, keep_open=False):
        seen.update(agent=agent, socket=socket, program=program, row=row, ladder=ladder, keep_open=keep_open)
        return {
            "session": "ses_newpass1111111",
            "message_id": 15606,
            "ring_id": 15607,
            "ring_to": f"program:{P}",
            "output": "ok",
            "returncode": 0,
        }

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


def test_blocking_clock_start_hint_requires_authored_release_reason(store: Store, start_seams, capsys):
    """The blocking notice teaches the existing release reason operand without releasing a pass."""
    assert O.cmd_start(
        P, mode="clock", store=store,
        env={"OPENCODE_SESSION_ID": "ses_lead1111111111"}, now=NOW,
    ) == 2
    out = capsys.readouterr().out
    assert (
        f"oc.sh optimizer release {P} --session ses_clock111111111 --why-file F"
    ) in out
    assert "F must contain your actual release reason" in out
    assert "content" not in start_seams
    assert Room.over(store).optimizer_passes(P)["items"] == []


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
    """Starts and warm resumes print real armed rings; blocking refusal and dry-run omit ring hints; no retired template."""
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
    assert "Template only (not runnable)" not in out
    if branch in ("refusal", "dry_run"):
        assert "no input was created" in out
        assert "Input wake" not in out
        assert "Completion wake" not in out
        assert "oc.sh ring --on" not in out
        assert "content" not in start_seams
    elif branch == "resume":
        assert f"Input wake armed for ses_tower111111111: ring M-" in out
        assert f"-> program:{P}" in out
        assert "single-shot on M-" in out and "covered:waiting" in out
        assert "multi-round final Result arrives via oc.sh steer --writes" in out
        assert "idempotent: oc.sh ring --on M-" in out
    else:
        assert f"Input wake armed for ses_newpass1111111: ring M-15607 -> program:{P}" in out
        assert "single-shot on M-15606 cover, incl. covered:waiting" in out
        assert "idempotent: oc.sh ring --on M-15606" in out
        assert ("multi-round final Result arrives via oc.sh steer --writes" in out) is (branch in ("tower", "veto"))
        assert start_seams["keep_open"] is (branch in ("tower", "veto"))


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
    )
    assert rc == 0
    assert called == []
    assert "already running: ses_onceover111111" in capsys.readouterr().out
    assert Room.over(store).session("ses_onceover111111", live=False)["data"]["live_state"] == "running"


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
    import oc_client
    monkeypatch.setattr(
        oc_client, "oc_interrupt",
        lambda sid: closed.append((sid, "opencode", None)) or (200, "{}"),
    )
    rc = O.cmd_once_over(
        store=store,
        now=NOW,
        env={},
    )
    assert rc == 0
    assert closed == [("ses_onceover222222", "opencode", None)]
    out = capsys.readouterr().out
    assert "optimizer-timed-out:ses_onceover222222" in out

    room = Room.over(store)
    sess = room.session("ses_onceover222222", live=False)["data"]
    assert sess["live_state"] == "stopped"

    msgs = room.messages(to="role:primary", state="waiting")["items"]
    assert len(msgs) == 1
    assert msgs[0]["kind"] == "notice"
    assert msgs[0]["sender"] == O.ONCE_OVER_JOB
    assert msgs[0]["key"] == "optimizer-timed-out:ses_onceover222222"


def test_once_over_refused_close_exits_nonzero_without_notice(
    store: Store, tmp_path: Path, monkeypatch, capsys
):
    """A refused listed-job close prints its refusal code, exits non-zero, and sends no notice."""
    _attest_unit(tmp_path, monkeypatch, unit="oc-engine-alert.service")  # listed oc-engine-alert job without the 'close' act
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
            return {
                "status": "already_absent", "detail": "The private host is already absent.",
                "pids": [], "unknown_proc_entries": [],
            }

    rc = O.cmd_once_over(store=store, now=NOW, env={}, host=FakeHost())
    assert rc == 0
    receipt = Room.over(store).stop_receipts(sid)["items"][0]
    assert receipt["entry_point"] == "oc_optimizer.cmd_once_over"
    assert host_calls == [(expected_call[0], {**expected_call[1], "stop_id": receipt["stop_id"]})]
    capsys.readouterr()


def test_duplicate_optimizer_engine_stop_owner_is_removed():
    assert not hasattr(O, "_stop_closed_session")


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
    """Branch 3 start: captures socket beneath role:primary's socket and launches in-process via real attested cmd_quick."""
    import oc_client
    import oc_seat

    _attest_unit(tmp_path, monkeypatch, unit="oc-optimizer.service")

    captured: dict[str, Any] = {}

    def fake_write(parent, title, content, tags=()):
        captured.update(parent=parent, title=title, content=content, tags=tags)
        return SOCK_AP

    # Exercise the real in-process oc_seat.cmd_quick(..., attested_job_start=True) path with real choose_seat.
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": "ses_newonceover111"}))
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))
    catalog = oc_seat.load_provider_catalog()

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

    assert captured["title"].endswith(" · quick-sol61-xhigh")
    room = Room.over(store)
    created = room.session("ses_newonceover111", live=False)["data"]
    assert created["started_by_job"] == O.ONCE_OVER_JOB
    assert created["parent"] is None
    assert created["close_on_done"] == 1
    assert created["socket"] == SOCK_AP
    assert created["engine"] == "opencode"
    assert created["requested_ladder"] == "global:*:wallclock_optimizers"
    assert created["requested_rung"] == "preferred:0"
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


def test_oc_optimizer_start_and_resume_admit_active_desk_run_via_core_owner(store: Store, start_seams, capsys):
    """Test #14 ([ap:5PS34L] Piece 4): cmd_start (veto/tower/clock+skip_clear) & cmd_resume admit active desk-run; refuse role:desk/finished/worker."""
    from engine.desk import schema as desk_schema

    desk_schema.ensure(store)
    with store.write("state") as tx:
        _seed_session(tx, "ses_desk_disp11111", program=None, role="desk", seat="role:desk", holds_seat=1)
        _seed_session(tx, "ses_dr_open1111111", program=None, role="desk-run", holds_seat=0)
        _seed_session(tx, "ses_dr_fin11111111", program=None, role="desk-run", holds_seat=0)
    with store.write("desk") as dtx:
        dtx.execute(
            "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
            "VALUES ('DK-O-OPEN', 'Desk-1', 'ses_dr_open1111111', 'ses_desk_disp11111', 'open', 1, 100.0, 0)"
        )
        dtx.execute(
            "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
            "VALUES ('DK-O-FIN', 'Desk-2', 'ses_dr_fin11111111', 'ses_desk_disp11111', 'finished', 2, 100.0, 0)"
        )

    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    dr_env = {"OPENCODE_SESSION_ID": "ses_dr_open1111111"}
    room = Room.over(store)

    # Free clock slot and set an active skip so clock mode exercises BOTH _require_holder AND record_pass_event(skip_clear).
    assert O.cmd_release(P, "ses_clock111111111", "free slot", store=store, env=lead_env, now=NOW) == 0
    assert O.cmd_skip(P, "4h", "temporary skip", False, store=store, env=lead_env, now=NOW + 1) == 0
    capsys.readouterr()

    # Active desk-run succeeds on veto, tower, clock (clearing active skip), and warm resume.
    assert O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 1", store=store, env=dr_env, now=NOW + 2) == 0
    assert start_seams["row"] == O.VETO_ROW and start_seams["keep_open"] is True
    start_seams.clear()
    capsys.readouterr()

    assert O.cmd_start(P, mode="tower", note="grill rev 1", store=store, env=dr_env, now=NOW + 3) == 0
    assert start_seams["row"] == O.TOWER_ROW and start_seams["keep_open"] is True
    start_seams.clear()
    capsys.readouterr()

    assert O.cmd_start(P, mode="clock", store=store, env=dr_env, now=NOW + 4) == 0
    assert start_seams["row"] == O.ROW and start_seams["keep_open"] is False
    assert room.optimizer_passes(P)["items"][0]["kind"] == "skip_clear"
    assert room.optimizer_passes(P)["items"][0]["by"] == "ses_dr_open1111111"
    start_seams.clear()
    capsys.readouterr()

    assert O.cmd_resume(P, "ses_veto1111111111", mode="veto", note="rev 2", store=store, env=dr_env, now=NOW + 5) == 0
    out_res = capsys.readouterr().out
    assert "Input wake armed for ses_veto1111111111:" in out_res
    assert "-> ses_dr_open1111111" in out_res

    # Standing role:desk, finished desk-run, and unseated worker exit 2 (no_authority) before any socket capture.
    for bad_sid in ("ses_desk_disp11111", "ses_dr_fin11111111", "ses_worker11111111"):
        start_seams.clear()
        rc_s = O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 1", store=store, env={"OPENCODE_SESSION_ID": bad_sid}, now=NOW + 6)
        out_s = capsys.readouterr().out
        assert rc_s == 2 and "no_authority" in out_s and "content" not in start_seams
        rc_r = O.cmd_resume(P, "ses_tower111111111", mode="tower", note="rev 2", store=store, env={"OPENCODE_SESSION_ID": bad_sid}, now=NOW + 7)
        out_r = capsys.readouterr().out
        assert rc_r == 2 and "no_authority" in out_r and "content" not in start_seams


def test_oc_optimizer_has_no_local_readonly_tx_or_duplicate_holds():
    """Test #15 ([ap:5PS34L] Piece 4): oc_optimizer.py has zero _ReadOnlyTx/_ReadOnlyCursor or local sessions.holds."""
    import ast
    import inspect

    src = (ROOT / "scripts" / "oc_optimizer.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    class_names = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    assert "_ReadOnlyTx" not in class_names
    assert "_ReadOnlyCursor" not in class_names
    assert "_ReadOnlyTx" not in src
    assert "_ReadOnlyCursor" not in src
    req_src = inspect.getsource(O._require_holder)
    assert "check_program_authority_snapshot" in req_src
    assert "sessions.holds(" not in req_src
    assert not hasattr(O, "completion_hint")


def test_oc_optimizer_start_reads_contract_c_receipt_and_prints_armed_ring(store: Store, tmp_path: Path, monkeypatch, capsys):
    """Test #18 ([ap:5PS34L] Piece 5): start_seat reads real v2 Contract C receipt; cmd_start prints armed/runnable wake; omits on refusal/dry-run."""
    from types import SimpleNamespace
    import oc_receipt

    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    monkeypatch.setattr(O, "write_socket", lambda parent, name, content, tags=("prog-recon",): SOCK_AP)

    # 1. Real v2 Contract C receipt with message_id/ring_id/ring_to -> armed wake line.
    rec_armed = oc_receipt.build_receipt(
        "ok",
        session="ses_veto_new111111",
        socket=SOCK_AP,
        agent="quick-neon-xhigh",
        root=P,
        allocation="created",
        ignited=True,
        message_id=15606,
        ring_id=15607,
        ring_to=f"program:{P}",
    )

    def fake_run_armed(cmd, **kw):
        oc_receipt.write_receipt_file(cmd[cmd.index("--receipt-file") + 1], rec_armed)
        return SimpleNamespace(returncode=0, stdout="noise without M number\n", stderr="")

    monkeypatch.setattr(O.subprocess, "run", fake_run_armed)
    rc = O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 1", store=store, env=lead_env, now=NOW)
    out = capsys.readouterr().out
    assert rc == 0
    assert (
        f"🛎️ Input wake armed for ses_veto_new111111: ring M-15607 -> program:{P} "
        "(single-shot on M-15606 cover, incl. covered:waiting; multi-round final Result arrives via oc.sh steer --writes; "
        "idempotent: oc.sh ring --on M-15606)"
    ) in out
    assert "Template only" not in out

    # 2. Deduped start (message_id present, ring_id=None) -> runnable oc.sh ring --on M-15606.
    rec_dedupe = oc_receipt.build_receipt(
        "ok",
        session="ses_tower_dup11111",
        socket=SOCK_AP,
        agent="quick-sol61-xhigh",
        root=P,
        allocation="adopted",
        ignited=True,
        message_id=15606,
        ring_id=None,
        ring_to=None,
    )
    monkeypatch.setattr(
        O.subprocess,
        "run",
        lambda cmd, **kw: (
            oc_receipt.write_receipt_file(cmd[cmd.index("--receipt-file") + 1], rec_dedupe),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
        )[1],
    )
    rc_dup = O.cmd_start(P, mode="tower", note="grill rev 1", store=store, env=lead_env, now=NOW)
    out_dup = capsys.readouterr().out
    assert rc_dup == 0
    assert (
        "🛎️ Input wake for ses_tower_dup11111: oc.sh ring --on M-15606 "
        "(single-shot on M-15606 cover, incl. covered:waiting; multi-round final Result arrives via oc.sh steer --writes)"
    ) in out_dup
    assert "Template only" not in out_dup

    # 3. Missing message_id fail-honest fallback points at oc.sh room mail --to <sid> --newest.
    fallback = O.format_completion_wake("ses_x", message_id=None, ring_id=None, ring_to=None)
    assert "oc.sh room mail --to ses_x --newest" in fallback and "Template only" not in fallback

    # 4. Blocking-pass refusal and --dry-run omit any ring hint completely.
    assert O.cmd_start(P, mode="clock", store=store, env=lead_env, now=NOW) == 2
    out_blk = capsys.readouterr().out
    assert "ses_clock111111111" in out_blk
    assert "oc.sh optimizer status" in out_blk and "oc.sh optimizer release" in out_blk
    assert "Input wake" not in out_blk and "Completion wake" not in out_blk and "oc.sh ring --on" not in out_blk and "Template only" not in out_blk

    assert O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 1", dry_run=True, store=store, env=lead_env, now=NOW) == 0
    out_dry = capsys.readouterr().out
    assert "--keep-open" in out_dry
    assert "Input wake" not in out_dry and "Completion wake" not in out_dry and "oc.sh ring --on" not in out_dry and "Template only" not in out_dry


def test_oc_optimizer_tower_veto_round1_done_then_warm_resume_and_atomic_ring(store: Store, monkeypatch, capsys):
    """Test #19 ([ap:5PS34L] Piece 5 · Option 4A): tower/veto keep-open survives Round 1 done; Round 2 warm resume commits steer+ring atomically and deduplicates with oc_ring."""
    from engine.state import messages as state_messages, sessions as state_sessions
    import oc_ring

    # 1. seat_command Option 4A guard: --keep-open on tower/veto only; ANALYST.wallclock raises ValueError.
    assert "--keep-open" in O.seat_command("quick-neon-xhigh", SOCK_AP, P, row=O.VETO_ROW, keep_open=True)
    assert "--keep-open" in O.seat_command("quick-sol61-xhigh", SOCK_AP, P, row=O.TOWER_ROW, keep_open=True)
    assert "--keep-open" not in O.seat_command("quick-sol61-xhigh", SOCK_AP, P, row=O.ROW, keep_open=False)
    with pytest.raises(ValueError, match="ANALYST.wallclock"):
        O.seat_command("quick-sol61-xhigh", SOCK_AP, P, row=O.ROW, keep_open=True)

    # 2. Seed a warm veto seat with close_on_done=0 (as started with --keep-open) and deliver Round 1 M1.
    veto_sid = "ses_vetowarm111111"
    with store.write("state") as tx:
        _seed_session(tx, veto_sid, row=O.VETO_ROW, close_on_done=0)
        m1, _ = state_messages.insert_message(
            tx,
            key="veto:round1:m1",
            kind="steer",
            sender="ses_lead1111111111",
            to=veto_sid,
            body="Round 1 veto",
            delivery="steer",
            now=NOW,
        )
        tx.execute(
            "UPDATE messages SET state='passed', passed_to=?, passed_at=?, passed_seq=1 WHERE id=?",
            (veto_sid, NOW + 1, int(m1["id"])),
        )
    # Round 1 done without --close leaves close_requested_at NULL because close_on_done == 0!
    state_sessions.stop(
        store,
        caller=veto_sid,
        kind="done",
        covers=int(m1["id"]),
        close=False,
        env={"OPENCODE_SESSION_ID": veto_sid},
        now=NOW + 2,
    )

    room = Room.over(store)
    assert room.session(veto_sid, live=False)["data"]["live_state"] == "running"

    # 3. Round 2 cmd_resume commits BOTH steer and completion ring to program:<P> atomically.
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    monkeypatch.setattr(O, "write_socket", lambda parent, name, content, tags=("prog-recon",): "[ap:SOCKR2]")
    rc = O.cmd_resume(P, veto_sid, mode="veto", note="rev 2 remediation", store=store, env=lead_env, now=NOW + 5)
    out = capsys.readouterr().out
    assert rc == 0
    assert f"-> program:{P}" in out

    steer_msg = room.message_by_key(f"optimizer:resume:{P}:[ap:SOCKR2]")["data"]
    assert steer_msg["kind"] == "steer" and steer_msg["to"] == veto_sid
    mid = int(steer_msg["id"])
    ring_msg = room.message_by_key(f"ring:program:{P}:{mid}")["data"]
    assert ring_msg["kind"] == "ring"
    assert ring_msg["to"] == f"program:{P}"
    assert ring_msg["wake"] == f"covered:{mid}"
    assert (
        f"ring M-{ring_msg['id']} -> program:{P} "
        f"(single-shot on M-{mid} cover, incl. covered:waiting; "
        f"multi-round final Result arrives via oc.sh steer --writes; idempotent: oc.sh ring --on M-{mid})"
    ) in out

    # 4. Retry of resume_seat and manual oc_ring.ring_on both deduplicate cleanly with zero duplicate rings!
    retry = O.resume_seat(veto_sid, "[ap:SOCKR2]", program=P, mode="veto", store=store, env=lead_env)
    assert retry == {"ok": True, "returncode": 0, "message_id": mid, "ring_id": int(ring_msg["id"]), "ring_to": f"program:{P}", "error": None}
    manual = oc_ring.ring_on(store, mid, env=lead_env)
    assert manual["created"] is False and manual["id"] == int(ring_msg["id"]) and manual["to"] == f"program:{P}"


def test_oc_optimizer_resume_seat_enforces_current_authority_in_tx_after_finish_run_and_handover(
    store: Store, monkeypatch, capsys, tmp_path: Path
):
    """Test #23 ([ap:5PS34L] rev 6 · Tower [ap:ACZQ0D] T-1): genuine Desk.finish_run and non-closing handover between preflight and resume_seat commit refuse no_authority with zero steer & zero ring."""
    import inspect
    from engine.desk import schema as desk_schema
    from engine.desk.store import Desk
    from engine.state import seat_write_modules, sessions as state_sessions

    desk_schema.ensure(store)
    room = Room.over(store)

    # Seed active open non-legacy desk-run W, standing role:desk, successor Conductor C2, and fault-matrix desk-runs.
    with store.write("state") as tx:
        _seed_session(tx, "ses_desk_disp23111", program=None, role="desk", seat="role:desk", holds_seat=1)
        _seed_session(tx, "ses_dr_case_a11111", program=None, role="desk-run", holds_seat=0)
        _seed_session(tx, "ses_dr_case_c_ok11", program=None, role="desk-run", holds_seat=0)
        _seed_session(tx, "ses_dr_case_c_leg1", program=None, role="desk-run", holds_seat=0)
        _seed_session(tx, "ses_dr_case_c_sup1", program=None, role="desk-run", holds_seat=0)
        _seed_session(tx, "ses_dr_case_c_fin1", program=None, role="desk-run", holds_seat=0)
        _seed_session(tx, "ses_dr_case_c_no11", program=None, role="desk-run", holds_seat=0)
        _seed_session(tx, "ses_condc211111111", role="conductor", seat=None, holds_seat=0)
        tx.execute("UPDATE sessions SET seat_number = 1 WHERE id = 'ses_lead1111111111'")
    with store.write("desk") as dtx:
        for rid, dsid, st_val, leg in (
            ("DK-T23-A", "ses_dr_case_a11111", "open", 0),
            ("DK-T23-C-OK", "ses_dr_case_c_ok11", "open", 0),
            ("DK-T23-C-LEG", "ses_dr_case_c_leg1", "open", 1),
            ("DK-T23-C-SUP", "ses_dr_case_c_sup1", "superseded", 0),
            ("DK-T23-C-FIN", "ses_dr_case_c_fin1", "finished", 0),
        ):
            dtx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                "VALUES (?, ?, ?, 'ses_desk_disp23111', ?, 1, 100.0, ?)",
                (rid, rid, dsid, st_val, leg),
            )

    # --- Case A: Genuine Desk.finish_run between _require_holder preflight and resume_seat commit ---
    # _require_holder succeeds; inside write_socket, real Desk.finish_run flips desk_runs.state -> 'finished'
    # while leaving ses_dr_case_a11111 open (close_requested_at IS NULL).
    w_env = {"OPENCODE_SESSION_ID": "ses_dr_case_a11111"}
    case_a_hook_ran = {"done": False}

    def write_socket_finish_run(parent, name, content, tags=("prog-recon",)):
        Desk(store).finish_run(run_id="DK-T23-A", caller="ses_dr_case_a11111", env=w_env, now=NOW + 1)
        case_a_hook_ran["done"] = True
        return "[ap:SCK23A]"

    monkeypatch.setattr(O, "write_socket", write_socket_finish_run)
    rc_a = O.cmd_resume(P, "ses_tower111111111", mode="tower", note="rev 6", store=store, env=w_env, now=NOW + 2)
    out_a = capsys.readouterr().out
    assert case_a_hook_ran["done"] is True
    assert room.session("ses_dr_case_a11111", live=False)["data"]["live_state"] == "running"
    assert rc_a != 0 and "no_authority" in out_a
    assert room.messages(to="ses_tower111111111", state="waiting")["items"] == []
    assert room.messages(to="ses_dr_case_a11111", state="waiting")["items"] == []

    # --- Case B: Genuine non-closing program:<P> seat handover between _require_holder preflight and resume_seat commit ---
    # C1 holds program:<P>; _require_holder succeeds; inside write_socket, real sessions.seat transfers
    # program:<P> to C2 with handoff_close_outgoing=False while C1 stays open (close_requested_at IS NULL).
    c1_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    case_b_hook_ran = {"done": False}

    def write_socket_handover(parent, name, content, tags=("prog-recon",)):
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx,
                seat=f"program:{P}",
                session="ses_condc211111111",
                expect_holder="ses_lead1111111111",
                first_input={
                    "key": f"handover:{P}:c2",
                    "kind": "steer",
                    "sender": "ses_lead1111111111",
                    "body": "handover to C2",
                    "delivery": "steer",
                },
                caller="ses_lead1111111111",
                env=c1_env,
                handoff_close_outgoing=False,
                now=NOW + 3,
            )
        case_b_hook_ran["done"] = True
        return "[ap:SCK23B]"

    monkeypatch.setattr(O, "write_socket", write_socket_handover)
    rc_b = O.cmd_resume(P, "ses_veto1111111111", mode="veto", note="rev 6", store=store, env=c1_env, now=NOW + 4)
    out_b = capsys.readouterr().out
    assert case_b_hook_ran["done"] is True
    assert room.session("ses_lead1111111111", live=False)["data"]["live_state"] == "running"
    assert room.session("ses_lead1111111111", live=False)["data"]["holds_seat"] is False
    assert rc_b != 0 and "no_authority" in out_b
    assert room.messages(to="ses_veto1111111111", state="waiting")["items"] == []
    assert [m for m in room.messages(to=f"program:{P}", state="waiting")["items"] if m["kind"] == "ring"] == []
    assert room.messages(to="ses_lead1111111111", state="waiting")["items"] == []

    # --- Case C: Direct resume_seat fault matrix, missing desk_runs fail-closed, & happy-path parity ---
    # (i) standing role:desk & (ii) legacy/superseded/finished/no-row desk-run -> no_authority, zero steer/ring.
    for bad_sid in (
        "ses_desk_disp23111",
        "ses_dr_case_c_leg1",
        "ses_dr_case_c_sup1",
        "ses_dr_case_c_fin1",
        "ses_dr_case_c_no11",
    ):
        res_bad = O.resume_seat(
            "ses_tower111111111", f"[ap:BAD{bad_sid[-3:].upper()}]",
            program=P, mode="tower", store=store, env={"OPENCODE_SESSION_ID": bad_sid},
        )
        assert res_bad["ok"] is False and "no_authority" in (res_bad["error"] or "")
        assert res_bad["message_id"] is None and res_bad["ring_id"] is None and res_bad["ring_to"] is None
    assert room.messages(to="ses_tower111111111", state="waiting")["items"] == []

    # (iii) State-only store missing desk_runs -> fail-closed unknown_coverage, zero steer/ring.
    with Store.open(tmp_path / "state-only-23.sqlite3", create=True) as s_only:
        ensure_state(s_only)
        with s_only.write("state") as tx:
            tx.execute("INSERT INTO programs (id, kind, lifecycle, excluded_families) VALUES (?, 'full', 'open', '[]')", (P,))
            _seed_session(tx, "ses_dr_nodsk111111", program=None, role="desk-run", holds_seat=0)
            _seed_session(tx, "ses_tower_nodsk111", row=O.TOWER_ROW)
        res_cov = O.resume_seat(
            "ses_tower_nodsk111", "[ap:SCKCOV]",
            program=P, mode="tower", store=s_only, env={"OPENCODE_SESSION_ID": "ses_dr_nodsk111111"},
        )
        assert res_cov["ok"] is False and "unknown_coverage" in (res_cov["error"] or "")
        assert Room.over(s_only).messages(to="ses_tower_nodsk111", state="waiting")["items"] == []

    # (iv) Happy-path atomic steer+ring parity for program:<P> (C2), role:primary, and active open desk-run.
    for caller_sid, sock, expect_waiter in (
        ("ses_condc211111111", "[ap:SCK23C1]", f"program:{P}"),
        ("ses_mgr11111111111", "[ap:SCK23C2]", "role:primary"),
        ("ses_dr_case_c_ok11", "[ap:SCK23C3]", "ses_dr_case_c_ok11"),
    ):
        ok_res = O.resume_seat(
            "ses_tower111111111", sock,
            program=P, mode="tower", store=store, env={"OPENCODE_SESSION_ID": caller_sid},
        )
        assert ok_res["ok"] is True and ok_res["returncode"] == 0
        assert ok_res["ring_to"] == expect_waiter
        m_steer = room.message(ok_res["message_id"])["data"]
        m_ring = room.message(ok_res["ring_id"])["data"]
        assert m_steer["kind"] == "steer" and m_steer["to"] == "ses_tower111111111"
        assert m_ring["kind"] == "ring" and m_ring["to"] == expect_waiter and m_ring["wake"] == f"covered:{ok_res['message_id']}"

    # Mechanical check: resume_seat delegates directly to core sessions.holds_program_authority (zero local holds()).
    res_src = inspect.getsource(O.resume_seat)
    assert "holds_program_authority(" in res_src
    assert ".holds(" not in res_src


# ------------------------------------------------------------------------------ Stage 2 real-owner ladder repair (T1-T5, T7, T9)


def _open_real_veto_env(
    tmp_path: Path,
    monkeypatch,
    *,
    seed_veto_ladder: bool = True,
    neon_gate_state: str | None = "open",
    extra_programs: tuple[tuple[str, str, str], ...] = (),
):
    """Build a fresh private Store/Room/Allocator/neon_gate + real oc_seat.cmd_quick harness (only transport leaves stubbed)."""
    import oc_backend
    import oc_client
    import oc_receipt
    import oc_seat
    from engine import state as state_pkg
    from engine.state import StateRefused, sessions as state_sessions

    db_path = tmp_path / "veto-real.sqlite3"
    mgr_sid = "ses_mgr_real_00001"
    lead_sid = "ses_lead_real_0001"
    mgr_env = {"OPENCODE_SESSION_ID": mgr_sid}
    lead_env = {"OPENCODE_SESSION_ID": lead_sid}
    run_dir = tmp_path / "runs"
    cwd = tmp_path / "cwd"
    run_dir.mkdir(exist_ok=True)
    cwd.mkdir(exist_ok=True)

    st = Store.open(db_path, create=True)
    ensure_state(st)
    ensure_optimizer(st)
    ensure_alloc(st)
    ensure_desk(st)
    prog_cards.ensure(st)
    ensure_purge(st)
    ensure_refusals(st)
    ensure_supervision(st)
    ensure_operations(st)
    ensure_login(st)
    ensure_neon_gate(st)

    cfg_path = tmp_path / "oc_config.json"
    cfg_path.write_text(
        json.dumps({"claude_max_seats": 10, "claude_quota_seven_day": 0.90}),
        encoding="utf-8",
    )
    claude_cfg_dir = tmp_path / "claude-cfg"
    claude_cfg_dir.mkdir(exist_ok=True)
    claude_preflight = {
        "label": "test-claude",
        "login": "test@example.com",
        "login_dir": str(claude_cfg_dir),
        "login_scope": "acct-test/org-test",
        "observed_scope": "acct-test/org-test",
        "profile_ok": True,
        "usage": {
            "five_hour": {"utilization": 10.0, "resets_at": "2027-01-16T00:00:00Z"},
            "seven_day": {"utilization": 20.0, "resets_at": "2027-01-22T00:00:00Z"},
        },
        "config_path": str(cfg_path),
    }

    with st.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, lifecycle, notes_ap, skyview, brief, project_map, excluded_families)
               VALUES (?, 'full', '[ap:OPT001] PROGRAM · Alpha', 'open', ?, '[ap:SKY001]', '[ap:BRF001]', '[ap:MAP001]', '[]')""",
            (P, NOTES_AP),
        )
        _seed_session(tx, lead_sid, program=P, role="conductor", seat=f"program:{P}", holds_seat=1)
        _seed_session(tx, mgr_sid, program=None, role="manager", seat="role:primary", holds_seat=1, socket="[ap:MGRDK1]")
        for prog_id, excl_json, p_lead_sid in extra_programs:
            tx.execute(
                """INSERT INTO programs (id, kind, title, lifecycle, notes_ap, skyview, brief, project_map, excluded_families)
                   VALUES (?, 'full', 'Extra', 'open', '[ap:NOTEEX]', '[ap:SKYEX1]', '[ap:BRFEX1]', '[ap:MAPEX1]', ?)""",
                (prog_id, excl_json),
            )
            _seed_session(tx, p_lead_sid, program=prog_id, role="conductor", seat=f"program:{prog_id}", holds_seat=1)

    if seed_veto_ladder:
        rc_seed = oc_room.main(
            [
                "allocator", "ladders", "set", "side_channel_veto",
                "--scope", "global",
                "--preferred", "neon-xhigh",
                "--acceptable", "opus55-xhigh",
                "--db", str(db_path), "--json",
            ],
            env=mgr_env,
        )
        assert rc_seed == 0

    if neon_gate_state is not None:
        set_neon_gate(st, state=neon_gate_state, expected_version=0, caller=mgr_sid, env=mgr_env, now=NOW - 10.0)

    room = Room.over(st)
    catalog = oc_seat.load_provider_catalog()
    host_events: list[tuple[str, str, str]] = []

    class _RealLaunchHost:
        def __init__(self) -> None:
            self.n = 0
            self.agents: dict[str, str | None] = {}

        def call(self, method: str, **params: Any) -> dict[str, Any]:
            self.n += 1
            is_neon = method == "antigravity"
            assert (is_neon and params.get("operation") == "launch") or method == "launch"
            engine = "antigravity" if is_neon else "claude"
            sid = f"{'agy' if is_neon else 'cc'}-22222222-2222-4222-8222-2222222222{self.n:02d}"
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
                "boot_id": "boot-real",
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
                        preflight=None if is_neon else claude_preflight,
                        start_args=params.get("start_args"),
                        catalog=catalog,
                        attested_peer=attested_peer,
                        now=NOW + self.n,
                    )
            except StateRefused as exc:
                host_events.append((engine, "refused", exc.code))
                raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
            host_events.append((engine, "started", sid))
            return {"session": sid}

    birth_host = _RealLaunchHost()
    oc_n = [0]

    def _fake_oc_create(**_kw):
        oc_n[0] += 1
        return (200, {"id": f"ses_real_oc_{oc_n[0]:06d}"})

    monkeypatch.setattr(oc_client, "oc_create_session", _fake_oc_create)
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *args, **kwargs: (204, None))

    socket_writes: list[dict[str, Any]] = []
    on_write_hook: list[Any] = [None]

    def _fake_write_socket(parent, title, content, tags=("prog-recon",)):
        ap = SOCK_AP if not socket_writes else f"[ap:SOCK{len(socket_writes) + 1:02d}]"
        socket_writes.append({"parent": parent, "title": title, "content": content, "tags": tags, "ap": ap})
        if on_write_hook[0] is not None:
            on_write_hook[0]()
        return ap

    monkeypatch.setattr(O, "write_socket", _fake_write_socket)

    subproc_cmds: list[list[str]] = []
    launched_receipts: list[dict[str, Any]] = []
    active_env_ref: list[dict[str, str]] = [lead_env]

    def _real_cmd_quick_run(cmd, **_kw):
        subproc_cmds.append(list(cmd))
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
                config_path=cfg_path,
                catalog=catalog,
                env=active_env_ref[0],
                receipt=rec,
            )
        except oc_backend.SeatError as exc:
            return SimpleNamespace(returncode=int(exc.exit_code or 1), stdout="", stderr=str(exc))
        if rc == 0:
            launched_receipts.append(dict(rec))
            oc_receipt.write_receipt_file(receipt_file, oc_receipt.build_receipt("ok", **rec))
        return SimpleNamespace(returncode=rc, stdout=f"{rec.get('session', '')} M-1\n", stderr="")

    monkeypatch.setattr(O.subprocess, "run", _real_cmd_quick_run)
    return {
        "store": st,
        "room": room,
        "db_path": db_path,
        "mgr_sid": mgr_sid,
        "mgr_env": mgr_env,
        "lead_env": lead_env,
        "active_env_ref": active_env_ref,
        "socket_writes": socket_writes,
        "on_write_hook": on_write_hook,
        "subproc_cmds": subproc_cmds,
        "launched_receipts": launched_receipts,
        "host_events": host_events,
        "host_agents": birth_host.agents,
        "birth_host": birth_host,
    }


def test_veto_start_commissioned_via_room_cli_bare_rungs_and_ladder_flag(tmp_path: Path, monkeypatch, capsys):
    """T1: Room-CLI commissioned bare global:*:side_channel_veto -> cmd_start emits --ladder (no --agent) -> cmd_quick stamps requested_ladder & requested_rung."""
    ctx = _open_real_veto_env(tmp_path, monkeypatch, seed_veto_ladder=True, neon_gate_state="open")
    try:
        capsys.readouterr()
        rc = O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 2", store=ctx["store"], env=ctx["lead_env"], now=NOW)
        assert rc == 0
        assert len(ctx["subproc_cmds"]) == 1
        cmd = ctx["subproc_cmds"][0]
        assert "--ladder" in cmd and cmd[cmd.index("--ladder") + 1] == "global:*:side_channel_veto"
        assert "--agent" not in cmd
        assert cmd[cmd.index("--row") + 1] == O.VETO_ROW

        rec = ctx["launched_receipts"][0]
        sid = rec["session"]
        sess = ctx["room"].session(sid, live=False)["data"]
        assert rec["agent"] == "quick-neon-xhigh"
        assert ctx["host_agents"][sid] == "quick-neon-xhigh"
        assert sess["requested_ladder"] == "global:*:side_channel_veto"
        assert sess["requested_rung"] == "preferred:0"
        assert sess["row"] == O.VETO_ROW
        assert sess["engine"] == "antigravity"

        # Explicit on-ladder --agent opus55-xhigh normalizes to quick-opus55-xhigh and keeps --ladder provenance.
        rc_explicit = O.cmd_start(
            P, mode="veto", agent="opus55-xhigh", note="draft [ap:SPEC01] rev 2",
            store=ctx["store"], env=ctx["lead_env"], now=NOW + 1,
        )
        assert rc_explicit == 0
        assert len(ctx["subproc_cmds"]) == 2
        cmd2 = ctx["subproc_cmds"][1]
        assert "--ladder" in cmd2 and cmd2[cmd2.index("--ladder") + 1] == "global:*:side_channel_veto"
        assert "--agent" in cmd2 and cmd2[cmd2.index("--agent") + 1] == "quick-opus55-xhigh"
        rec2 = ctx["launched_receipts"][1]
        sid2 = rec2["session"]
        sess2 = ctx["room"].session(sid2, live=False)["data"]
        assert rec2["agent"] == "quick-opus55-xhigh"
        assert ctx["host_agents"][sid2] == "quick-opus55-xhigh"
        assert sess2["requested_ladder"] == "global:*:side_channel_veto"
        assert sess2["requested_rung"] == "acceptable:0"
        assert sess2["engine"] == "claude"
    finally:
        ctx["store"].close()


def test_veto_start_steps_down_to_quick_opus55_when_neon_gate_closed(tmp_path: Path, monkeypatch, capsys):
    """T2: closed neon_gate steps veto dry-run, socket title, and real cmd_quick down to quick-opus55-xhigh (acceptable:0)."""
    ctx = _open_real_veto_env(tmp_path, monkeypatch, seed_veto_ladder=True, neon_gate_state="closed")
    try:
        capsys.readouterr()
        rc_dry = O.cmd_start(
            P, mode="veto", note="draft [ap:SPEC01] rev 2", dry_run=True, store=ctx["store"], env=ctx["lead_env"], now=NOW
        )
        dry_out = capsys.readouterr().out
        assert rc_dry == 0
        assert ctx["socket_writes"] == []
        assert "quick-opus55-xhigh" in dry_out
        assert "neon_gate_closed" in dry_out
        assert "--ladder global:*:side_channel_veto" in dry_out
        assert "--agent " not in dry_out

        rc_live = O.cmd_start(
            P, mode="veto", note="draft [ap:SPEC01] rev 2", dry_run=False, store=ctx["store"], env=ctx["lead_env"], now=NOW
        )
        assert rc_live == 0
        assert len(ctx["socket_writes"]) == 1
        assert ctx["socket_writes"][0]["title"].endswith(" · quick-opus55-xhigh")
        rec = ctx["launched_receipts"][0]
        sid = rec["session"]
        sess = ctx["room"].session(sid, live=False)["data"]
        assert rec["agent"] == "quick-opus55-xhigh"
        assert ctx["host_agents"][sid] == "quick-opus55-xhigh"
        assert sess["engine"] == "claude"
        assert sess["requested_ladder"] == "global:*:side_channel_veto"
        assert sess["requested_rung"] == "acceptable:0"
        assert sess["row"] == O.VETO_ROW
    finally:
        ctx["store"].close()


def test_veto_start_exits_3_with_zero_socket_when_neon_gate_closed_and_claude_closed(tmp_path: Path, monkeypatch, capsys):
    """T3: closed neon_gate + closed or excluded claude exits 3 before write_socket or launch, with zero orphaned socket."""
    p_excl = "[ap:OPTEXC]"
    lead_excl = "ses_lead_excl_0001"
    ctx = _open_real_veto_env(
        tmp_path,
        monkeypatch,
        seed_veto_ladder=True,
        neon_gate_state="closed",
        extra_programs=((p_excl, '["claude"]', lead_excl),),
    )
    try:
        # Case A: alloc_program_policy.closed_families = ["claude"] written through real Allocator.
        Allocator(ctx["store"]).commit_directive_and_notify(
            program=P,
            expected_version=0,
            verb="run",
            closed_families=["claude"],
            message_body="close claude",
            env=ctx["mgr_env"],
        )
        capsys.readouterr()
        rc_a = O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 2", store=ctx["store"], env=ctx["lead_env"], now=NOW)
        out_a = capsys.readouterr().out
        assert rc_a == 3
        assert ctx["socket_writes"] == []
        assert ctx["subproc_cmds"] == []
        assert "ladder_exhausted" in out_a
        assert "neon_gate_closed" in out_a
        assert "pool_closed" in out_a

        # Case B: program excluded_families = ["claude"] + closed neon_gate.
        rc_b = O.cmd_start(
            p_excl, mode="veto", note="draft [ap:SPEC01] rev 2",
            store=ctx["store"], env={"OPENCODE_SESSION_ID": lead_excl}, now=NOW,
        )
        out_b = capsys.readouterr().out
        assert rc_b == 3
        assert ctx["socket_writes"] == []
        assert ctx["subproc_cmds"] == []
        assert "ladder_exhausted" in out_b
        assert "neon_gate_closed" in out_b
        assert "excluded_family" in out_b
    finally:
        ctx["store"].close()


def test_veto_start_toctou_gate_close_still_walks_in_cmd_quick(tmp_path: Path, monkeypatch, capsys):
    """T4: neon_gate open at pre-check, closed during write_socket -> forwarded --ladder lets cmd_quick walk F3 X1 to quick-opus55-xhigh."""
    ctx = _open_real_veto_env(tmp_path, monkeypatch, seed_veto_ladder=True, neon_gate_state="open")
    try:
        def _close_gate_during_capture():
            set_neon_gate(
                ctx["store"],
                state="closed",
                expected_version=1,
                caller=ctx["mgr_sid"],
                env=ctx["mgr_env"],
                now=NOW + 1.0,
            )

        ctx["on_write_hook"][0] = _close_gate_during_capture
        capsys.readouterr()
        rc = O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 2", store=ctx["store"], env=ctx["lead_env"], now=NOW)
        assert rc == 0
        # Real F3 X1 inside host refused Neon, and _walk_choose_seat_and_start walked to quick-opus55-xhigh.
        assert ("antigravity", "refused", "neon_gate_closed") in ctx["host_events"]
        rec = ctx["launched_receipts"][0]
        sid = rec["session"]
        assert ("claude", "started", sid) in ctx["host_events"]
        sess = ctx["room"].session(sid, live=False)["data"]
        assert rec["agent"] == "quick-opus55-xhigh"
        assert ctx["host_agents"][sid] == "quick-opus55-xhigh"
        assert sess["engine"] == "claude"
        assert sess["requested_ladder"] == "global:*:side_channel_veto"
        assert sess["requested_rung"] == "acceptable:0"
    finally:
        ctx["store"].close()


def test_veto_start_refuses_unmapped_role_when_ladder_absent_and_respects_exclusions_on_explicit_agent(
    tmp_path: Path, monkeypatch, capsys
):
    """T5: absent side_channel_veto refuses unmapped_role (exit 3), respects closed_families on explicit --agent, and permits off-ladder explicit --agent without --ladder."""
    ctx = _open_real_veto_env(tmp_path, monkeypatch, seed_veto_ladder=False, neon_gate_state="open")
    try:
        # (a) Absent side_channel_veto + default veto -> exit 3 unmapped_role, zero socket.
        capsys.readouterr()
        rc_a = O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 2", store=ctx["store"], env=ctx["lead_env"], now=NOW)
        out_a = capsys.readouterr().out
        assert rc_a == 3
        assert "unmapped_role" in out_a
        assert ctx["socket_writes"] == []
        assert ctx["subproc_cmds"] == []

        # (b) Explicit --agent quick-opus55-xhigh with closed_families=["claude"] -> exit 3 pool_closed, zero socket.
        Allocator(ctx["store"]).commit_directive_and_notify(
            program=P,
            expected_version=0,
            verb="run",
            closed_families=["claude"],
            message_body="close claude",
            env=ctx["mgr_env"],
        )
        capsys.readouterr()
        rc_b = O.cmd_start(
            P, mode="veto", agent="quick-opus55-xhigh", note="draft [ap:SPEC01] rev 2",
            store=ctx["store"], env=ctx["lead_env"], now=NOW,
        )
        out_b = capsys.readouterr().out
        assert rc_b == 3
        assert "pool_closed" in out_b
        assert ctx["socket_writes"] == []
        assert ctx["subproc_cmds"] == []

        # (c) Explicit off-ladder --agent quick-sol61-xhigh with chatgpt open -> exit 0, --agent without --ladder, requested_ladder NULL.
        rc_c = O.cmd_start(
            P, mode="veto", agent="quick-sol61-xhigh", note="draft [ap:SPEC01] rev 2",
            store=ctx["store"], env=ctx["lead_env"], now=NOW,
        )
        assert rc_c == 0
        assert len(ctx["subproc_cmds"]) == 1
        cmd = ctx["subproc_cmds"][0]
        assert "--ladder" not in cmd
        assert "--agent" in cmd and cmd[cmd.index("--agent") + 1] == "quick-sol61-xhigh"
        rec = ctx["launched_receipts"][0]
        sid = rec["session"]
        sess = ctx["room"].session(sid, live=False)["data"]
        assert rec["agent"] == "quick-sol61-xhigh"
        assert sess["engine"] == "opencode"
        assert sess["requested_ladder"] is None
        assert sess["requested_rung"] is None
    finally:
        ctx["store"].close()


def test_veto_warm_resume_preserved_after_ladder_start(tmp_path: Path, monkeypatch, capsys):
    """T7: warm cmd_resume stays intact on a real ladder-started ANALYST.veto session."""
    ctx = _open_real_veto_env(tmp_path, monkeypatch, seed_veto_ladder=True, neon_gate_state="open")
    try:
        capsys.readouterr()
        assert O.cmd_start(P, mode="veto", note="draft [ap:SPEC01] rev 1", store=ctx["store"], env=ctx["lead_env"], now=NOW) == 0
        sid = ctx["launched_receipts"][0]["session"]
        sess = ctx["room"].session(sid, live=False)["data"]
        assert sess["requested_ladder"] == "global:*:side_channel_veto"
        assert sess["row"] == O.VETO_ROW

        capsys.readouterr()
        rc_res = O.cmd_resume(P, sid, mode="veto", note="rev 2", store=ctx["store"], env=ctx["lead_env"], now=NOW + 60)
        assert rc_res == 0
        assert f"resumed warm: {sid}" in capsys.readouterr().out
        resume_sock = ctx["socket_writes"][-1]["ap"]
        msgs = ctx["room"].messages(to=sid, state="waiting")["items"]
        steer_msgs = [m for m in msgs if m["kind"] == "steer" and m["record"] == resume_sock]
        assert len(steer_msgs) == 1
    finally:
        ctx["store"].close()


@pytest.mark.parametrize(
    ("mode", "role_name", "local_name", "expected_row", "note"),
    [
        ("veto", "side_channel_veto", "local_veto_review", O.VETO_ROW, "draft [ap:SPEC01] rev 3"),
        ("tower", "wallclock_optimizers", "local_tower_review", O.TOWER_ROW, "flight rev 3"),
        ("clock", "wallclock_optimizers", "local_tower_review", O.ROW, None),
    ],
    ids=["veto", "tower", "clock"],
)
def test_program_scoped_role_mapped_ladder_identity_preserved_at_launch(
    tmp_path: Path, monkeypatch, capsys, mode: str, role_name: str, local_name: str, expected_row: str, note: str | None
):
    """T9: differently named R14 program-scoped role ladders survive cmd_start -> oc_seat.cmd_quick for veto, tower, and clock."""
    import oc_seat
    import oc_seat_posture

    ctx = _open_real_veto_env(
        tmp_path,
        monkeypatch,
        seed_veto_ladder=True,
        neon_gate_state="open",
    )
    try:
        catalog = oc_seat.load_provider_catalog()
        # Commission canonical global wallclock_optimizers alongside canonical global side_channel_veto.
        assert oc_room.main(
            [
                "allocator", "ladders", "set", "wallclock_optimizers",
                "--scope", "global",
                "--preferred", "sol61-xhigh,opus55-xhigh",
                "--acceptable", "sol61-max,opus55-max",
                "--last-resort", "neon-xhigh",
                "--db", str(ctx["db_path"]), "--json",
            ],
            env=ctx["mgr_env"],
        ) == 0

        # Commission differently named R14 program-scoped role ladder as program holder.
        expected_ladder = f"program:{P}:{local_name}"
        assert oc_room.main(
            [
                "allocator", "ladders", "set", local_name,
                "--scope", f"program:{P}",
                "--roles", role_name,
                "--preferred", "opus55-xhigh",
                "--db", str(ctx["db_path"]), "--json",
            ],
            env=ctx["lead_env"],
        ) == 0

        if mode == "clock":
            monkeypatch.setattr(
                O,
                "digest",
                lambda program, since=None, until=None, out=None, use_cache=True, *, room=None: (
                    tmp_path / "digest.md",
                    {"window": {"since": int((NOW - 3 * HOUR) * 1000)}},
                ),
            )

        selected = oc_seat_posture.choose_seat(
            role_name,
            P,
            None,
            None,
            None,
            True,
            room=ctx["room"],
            catalog=catalog,
            prefer_quick=True,
        )
        assert selected.ladder == expected_ladder
        assert selected.agent == "quick-opus55-xhigh"
        assert selected.rung == "preferred:0"

        # Live launch first so pre-fix red proof exercises real oc_seat.cmd_quick birth end-to-end.
        capsys.readouterr()
        rc_live = O.cmd_start(
            P, mode=mode, note=note, dry_run=False, store=ctx["store"], env=ctx["lead_env"], now=NOW
        )
        assert rc_live == 0
        rec = ctx["launched_receipts"][-1]
        sid = rec["session"]
        sess = ctx["room"].session(sid, live=False)["data"]
        assert sess["requested_ladder"] == expected_ladder
        assert sess["requested_rung"] == "preferred:0"
        assert rec["agent"] == "quick-opus55-xhigh"
        assert ctx["host_agents"][sid] == "quick-opus55-xhigh"
        assert sess["engine"] == "claude"
        assert sess["row"] == expected_row
        assert ctx["socket_writes"][-1]["title"].endswith(" · quick-opus55-xhigh")

        cmd = ctx["subproc_cmds"][-1]
        assert "--ladder" in cmd and cmd[cmd.index("--ladder") + 1] == expected_ladder
        assert "--agent" not in cmd
        assert cmd[cmd.index("--row") + 1] == expected_row

        # Dry-run also prints the exact qualified --ladder with zero --agent and zero socket writes.
        if mode == "clock":
            assert O.cmd_release(P, sid, "free slot for dry-run check", store=ctx["store"], env=ctx["lead_env"], now=NOW + 1) == 0
        sockets_before = len(ctx["socket_writes"])
        capsys.readouterr()
        rc_dry = O.cmd_start(
            P, mode=mode, note=note, dry_run=True, store=ctx["store"], env=ctx["lead_env"], now=NOW + 2
        )
        dry_out = capsys.readouterr().out
        assert rc_dry == 0
        assert len(ctx["socket_writes"]) == sockets_before
        assert f"--ladder {expected_ladder}" in dry_out
        assert "--agent " not in dry_out
    finally:
        ctx["store"].close()


def test_program_scoped_role_mapped_ladder_walks_local_rungs_on_toctou_gate_close(tmp_path: Path, monkeypatch, capsys):
    """T9 walk proof: closing neon_gate during capture walks the local R14 role ladder (can_walk=True), not the canonical global ladder."""
    p_walk = "[ap:OPTWLK]"
    lead_walk_sid = "ses_lead_walk_0001"
    lead_walk_env = {"OPENCODE_SESSION_ID": lead_walk_sid}
    ctx = _open_real_veto_env(
        tmp_path,
        monkeypatch,
        seed_veto_ladder=True,
        neon_gate_state="open",
        extra_programs=((p_walk, "[]", lead_walk_sid),),
    )
    try:
        # local_walk_veto prefers neon-xhigh and falls back to sol61-xhigh (whereas global side_channel_veto falls back to opus55-xhigh).
        expected_walk_ladder = f"program:{p_walk}:local_walk_veto"
        assert oc_room.main(
            [
                "allocator", "ladders", "set", "local_walk_veto",
                "--scope", f"program:{p_walk}",
                "--roles", "side_channel_veto",
                "--preferred", "neon-xhigh",
                "--acceptable", "sol61-xhigh",
                "--db", str(ctx["db_path"]), "--json",
            ],
            env=lead_walk_env,
        ) == 0

        def _close_gate_during_capture():
            set_neon_gate(
                ctx["store"],
                state="closed",
                expected_version=1,
                caller=ctx["mgr_sid"],
                env=ctx["mgr_env"],
                now=NOW + 50.0,
            )

        ctx["active_env_ref"][0] = lead_walk_env
        ctx["on_write_hook"][0] = _close_gate_during_capture
        capsys.readouterr()
        rc_walk = O.cmd_start(
            p_walk, mode="veto", note="walk local ladder", store=ctx["store"], env=lead_walk_env, now=NOW + 40
        )
        assert rc_walk == 0
        assert ("antigravity", "refused", "neon_gate_closed") in ctx["host_events"]
        walk_rec = ctx["launched_receipts"][-1]
        walk_sess = ctx["room"].session(walk_rec["session"], live=False)["data"]
        assert walk_sess["requested_ladder"] == expected_walk_ladder
        assert walk_sess["requested_rung"] == "acceptable:0"
        assert walk_rec["agent"] == "quick-sol61-xhigh"
        assert walk_sess["engine"] == "opencode"
        assert walk_sess["row"] == O.VETO_ROW
        walk_cmd = ctx["subproc_cmds"][-1]
        assert "--ladder" in walk_cmd and walk_cmd[walk_cmd.index("--ladder") + 1] == expected_walk_ladder
        assert "--agent" not in walk_cmd
    finally:
        ctx["store"].close()


def test_once_over_preserves_resolved_qualified_role_mapped_ladder(tmp_path: Path, monkeypatch, capsys):
    """T9 once-over companion: cmd_once_over forwards exact resolved SeatChoice.ladder when a differently named global ladder maps wallclock_optimizers."""
    import oc_seat

    p2 = "[ap:OPT002]"
    ctx = _open_real_veto_env(
        tmp_path,
        monkeypatch,
        seed_veto_ladder=False,
        neon_gate_state="open",
        extra_programs=((p2, "[]", "ses_lead_two_0001"),),
    )
    try:
        # Canonical global wallclock_optimizers prefers neon-xhigh, while differently named global custom_once_over_clock
        # explicitly maps role wallclock_optimizers with preferred sol61-xhigh.
        assert oc_room.main(
            [
                "allocator", "ladders", "set", "wallclock_optimizers",
                "--scope", "global",
                "--preferred", "neon-xhigh",
                "--db", str(ctx["db_path"]), "--json",
            ],
            env=ctx["mgr_env"],
        ) == 0
        assert oc_room.main(
            [
                "allocator", "ladders", "set", "custom_once_over_clock",
                "--scope", "global",
                "--roles", "wallclock_optimizers",
                "--preferred", "sol61-xhigh",
                "--db", str(ctx["db_path"]), "--json",
            ],
            env=ctx["mgr_env"],
        ) == 0

        _attest_unit(tmp_path, monkeypatch, unit="oc-optimizer.service")
        catalog = oc_seat.load_provider_catalog()
        capsys.readouterr()

        rc = O.cmd_once_over(
            store=ctx["store"],
            now=NOW,
            env={},
            write=lambda parent, title, content, tags=(): (
                ctx["socket_writes"].append({"parent": parent, "title": title, "content": content, "tags": tags})
                or SOCK_AP
            ),
            host=ctx["birth_host"],
            catalog=catalog,
        )
        assert rc == 0
        assert ctx["socket_writes"][-1]["title"].endswith(" · quick-sol61-xhigh")
        oo_sids = [
            s["id"]
            for s in ctx["room"].running_sessions(live=False)["items"]
            if s.get("started_by_job") == O.ONCE_OVER_JOB
        ]
        assert len(oo_sids) == 1
        oo_row = ctx["room"].session(oo_sids[0], live=False)["data"]
        assert oo_row["requested_ladder"] == "global:*:custom_once_over_clock"
        assert oo_row["requested_rung"] == "preferred:0"
        assert oo_row["engine"] == "opencode"
    finally:
        ctx["store"].close()


def test_multi_round_terminal_notice_and_truthful_waiting_ring(store: Store, tmp_path: Path):
    """LOCKED [ap:E0312U] rev 1 ([ap:D77OPT]): Tower/veto terminal steer --writes, truthful wake/ring wording, and per-input covered:waiting."""
    import prompt_composer
    from engine.msg.store import Mail
    from engine.msg.worker import pass_one
    from engine.state import messages as state_messages, sessions as state_sessions

    records = {
        "name": f"{P} PROGRAM · Alpha",
        "kind": "full",
        "quick": False,
        "plan": "[ap:BRF001]",
        "skyview": "[ap:SKY001]",
        "maps": ["[ap:MAP001]"],
        "notes_ap": NOTES_AP,
        "hot_list": {"handle": HOT_AP},
    }

    # 1. Prompt contract: Tower and veto compose_prompt require terminal steer "<program>" --writes; clock stays unchanged.
    for mode in ("tower", "veto"):
        prompt = O.compose_prompt(
            program=P,
            records=records,
            allocator={"lines": 2},
            closed=[],
            note="check rev 1",
            mode=mode,
        )
        assert f'steer "{P}" --writes' in prompt
        assert "card --done --covers" in prompt
        assert "card --waiting --covers" in prompt
        assert "single-shot" in prompt

    clock_prompt = O.compose_prompt(
        program=P,
        records=records,
        since=NOW - 3600.0,
        until=NOW,
        digest_path="/tmp/digest.md",
        previous=None,
        allocator={"lines": 2},
        closed=[],
        note="routine pass",
        mode="clock",
    )
    assert f'steer "{P}" --writes' not in clock_prompt
    assert f'oc.sh optimizer done "{P}"' in clock_prompt

    # 2. CLI wake wording: single-shot per-input wording (no "Completion wake"), plus multi-round steer notice guidance.
    armed_multi = O.format_completion_wake(
        "ses_tower111111111",
        message_id=30598,
        ring_id=30599,
        ring_to=f"program:{P}",
        multi_round=True,
    )
    assert "Completion wake" not in armed_multi
    assert "🛎️ Input wake armed for ses_tower111111111: ring M-30599" in armed_multi
    assert "single-shot on M-30598 cover, incl. covered:waiting" in armed_multi
    assert "multi-round final Result arrives via oc.sh steer --writes" in armed_multi

    armed_single = O.format_completion_wake(
        "ses_clock111111111",
        message_id=30600,
        ring_id=30601,
        ring_to=f"program:{P}",
        multi_round=False,
    )
    assert "Completion wake" not in armed_single
    assert "🛎️ Input wake armed for ses_clock111111111: ring M-30601" in armed_single
    assert "single-shot on M-30600 cover, incl. covered:waiting" in armed_single
    assert "multi-round final Result" not in armed_single

    deduped_multi = O.format_completion_wake(
        "ses_tower111111111",
        message_id=30598,
        ring_id=None,
        ring_to=None,
        multi_round=True,
    )
    assert "Completion wake" not in deduped_multi
    assert "🛎️ Input wake for ses_tower111111111: oc.sh ring --on M-30598" in deduped_multi
    assert "single-shot on M-30598 cover, incl. covered:waiting" in deduped_multi
    assert "multi-round final Result arrives via oc.sh steer --writes" in deduped_multi

    missing_mid = O.format_completion_wake(
        "ses_tower111111111",
        message_id=None,
        ring_id=None,
        ring_to=None,
        multi_round=True,
    )
    assert "Completion wake" not in missing_mid
    assert "🛎️ Input wake for ses_tower111111111:" in missing_mid

    # 3. End-to-end [ap:IILZEM] multi-round sequence: resume_seat -> M1 covered:waiting -> pass_one -> M2 done.
    lead_env = {"OPENCODE_SESSION_ID": "ses_lead1111111111"}
    tower_env = {"OPENCODE_SESSION_ID": "ses_tower111111111"}
    worker_env = {"OPENCODE_SESSION_ID": "ses_worker11111111"}

    # Give the held Conductor a passed seat_input so pass_one clears first_input_gate.
    with store.write("state") as tx:
        lead_m0, _ = state_messages.insert_message(
            tx,
            key="conductor:init:m0",
            kind="steer",
            sender="ses_mgr11111111111",
            to="ses_lead1111111111",
            body="Conductor init",
            delivery="steer",
            now=NOW - 10.0,
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'ses_lead1111111111', passed_at = ?, passed_seq = 1 WHERE id = ?",
            (NOW - 9.0, int(lead_m0["id"])),
        )
        tx.execute(
            "UPDATE sessions SET seat_input = ? WHERE id = 'ses_lead1111111111'",
            (int(lead_m0["id"]),),
        )

    res = O.resume_seat(
        "ses_tower111111111",
        SOCK_AP,
        program=P,
        mode="tower",
        store=store,
        env=lead_env,
    )
    assert res["ok"] is True
    m1_id = int(res["message_id"])
    r1_id = int(res["ring_id"])

    room = Room.over(store)
    r1_row = room.message(r1_id)["data"]
    assert "finished M-" not in (r1_row["body"] or "")
    assert r1_row["body"] == f"session ses_tower111111111 wake on M-{m1_id}"

    # Pass M1 to Tower, then Tower pauses on intermediate card --waiting --covers M1.
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'ses_tower111111111', passed_at = ?, passed_seq = 1 WHERE id = ?",
            (NOW + 1.0, m1_id),
        )
    state_sessions.stop(
        store,
        caller="ses_tower111111111",
        covers=m1_id,
        kind="waiting",
        env=tower_env,
        now=NOW + 2.0,
    )

    # evaluate_wake must STILL fire covered:waiting strictly per-input (preserving Grill Me).
    with store.write("state") as tx:
        r1_live = dict(tx.execute("SELECT * FROM messages WHERE id = ?", (r1_id,)).fetchone())
        assert state_messages.evaluate_wake(tx, r1_live, now=NOW + 3.0) == (True, "covered:waiting", None)

    delivered: list[tuple[str, str]] = []

    def _fake_oc_prompt(sid: str, text: str, **_kw: Any) -> tuple[int, dict[str, Any]]:
        delivered.append((sid, text))
        return 200, {"id": "oc-msg-1"}

    pass_res = pass_one(
        store,
        r1_id,
        halt_lock_path=tmp_path / "no-halt.lock",
        opencode_prompt=_fake_oc_prompt,
        capture_self_witness=lambda _pid: {"pid": 1234, "pid_start": 5678, "boot_id": "boot-1"},
        catalog={"providers": {}},
        clock=lambda: NOW + 4.0,
    )
    assert pass_res["outcome"] == "passed"
    assert len(delivered) == 1
    target_sid, delivered_text = delivered[0]
    assert target_sid == "ses_lead1111111111"
    assert "finished M-" not in delivered_text
    assert f"session ses_tower111111111 wake on M-{m1_id}" in delivered_text
    assert (
        "(rang_on: covered:waiting) "
        "(intermediate stop; this single-shot ring is spent and will not fire again)"
    ) in delivered_text

    # Later answer M2 arrives and Tower finishes with card --done --covers M2; spent ring R1 stays passed.
    m2_row, _ = Mail(store).send(
        kind="steer",
        to="ses_tower111111111",
        delivery="steer",
        key="answer:round-2",
        body="author answer",
        env=worker_env,
        now=NOW + 5.0,
    )
    m2_id = int(m2_row["id"])
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'ses_tower111111111', passed_at = ?, passed_seq = 2 WHERE id = ?",
            (NOW + 6.0, m2_id),
        )
    state_sessions.stop(
        store,
        caller="ses_tower111111111",
        covers=m2_id,
        kind="done",
        env=tower_env,
        now=NOW + 7.0,
    )
    r1_after = room.message(r1_id)["data"]
    assert r1_after["state"] == "passed"
    assert r1_after["rang_on"] == "covered:waiting"

    # 4. Repository doctrine and return-loop docs carry the single-shot / terminal steer --writes rule with zero slot drift.
    assert prompt_composer.check_all_profiles() == []
    for rel in (
        "agents/prompts/quick_worker_doctrine.md",
        "agents/prompts/worker_doctrine.md",
        "agents/prompts/conductor.md",
        "docs/conductor-return-loop.md",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "single-shot" in text, rel
        assert "--writes" in text, rel

