"""Comprehensive real-boundary tests for Unit 8 O1 standing clients, check-in, and C0 hand-off declarations.

Covers every locked Unit 8 §15 (`15-s15-FFE6L8.md:324, 328`) standing test ID plus:
- `config/standing_roles.toml` static schema & zero env override;
- `scripts/manager_session_ids.py` syntax-only pruning (`import_historical_title` removed);
- `scripts/systemd/oc-standing-recover.{service,timer}` and `oc-check-in.{service,timer}` U8-P14 literals & basis;
- `config/field_ownership.toml` `[[non_session_actors]]` and `[[units]]` declarations;
- `Room.seat_latest_number` functional behavior and un-hinted covering-index `EXPLAIN QUERY PLAN`;
- M1 `oc_ring.checkin` integration renewing standing holder deadlines and stamping `last_checkin_at`.

Runs strictly on `tmp_path` and `Store.memory()` with zero live-store contact and zero fake `sys.modules`.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
from pathlib import Path
import tomllib
from typing import Any

import pytest

import allocator_providers
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import fillers as login_fillers
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.msg.store import Mail
from engine.operations import ensure as operations_ensure
from engine.purge import schema as purge_schema
from engine.refusals import schema as refusals_schema
from engine.room import Room
import engine.room as room_mod
from engine.state import (
    programs,
    schema as state_schema,
    seal_write_modules,
    seat_write_modules,
    sessions,
    start_write_modules,
)
import engine.state.sessions as sessions_mod
from engine.store import Store
from engine.supervision import schema as supervision_schema
import manager_session_ids as msid
import oc_client
import oc_ring
import oc_seat
from oc_seat_posture import SeatChoice
import oc_standing

@pytest.fixture(autouse=True)
def _offline_instruction_entries(monkeypatch):
    """Keep the native PUT leaf private beside the existing native-create fakes."""
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
CONFIG_DIR = REPO_ROOT / "config"
SYSTEMD_DIR = SCRIPTS_DIR / "systemd"

_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6-sol": {"family": "openai", "provider": "openai"},
        "xai/grok-4-7": {"family": "xai", "provider": "xai"},
        "antigravity/gemini-4-neon": {"family": "google", "provider": "antigravity"},
    },
    "ladders": {},
}

_NOW = 1_800_000_000.0
_CC_BINDING_SECRET = "test-cc-binding-secret"
_CC_BINDING_SHA256 = hashlib.sha256(_CC_BINDING_SECRET.encode("utf-8")).hexdigest()


def _cc_env(sid: str, *, generation: int = 1) -> dict[str, str]:
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": str(generation),
        "CC_CONTEXT_BINDING": _CC_BINDING_SECRET,
    }


def _f5_ctx() -> Any:
    return identity.load_extension_fillers().context_for("F5")


_CLAUDE_PREFLIGHT: dict[str, Any] = {
    "label": "test-max",
    "login": "test@example.com",
    "login_dir": "/tmp/test-claude-dir",
    "login_scope": "test-account/test-org",
    "observed_scope": "test-account/test-org",
    "profile_ok": True,
    "usage": {
        "five_hour": {"utilization": 10.0},
        "seven_day": {"utilization": 20.0},
    },
}


def _make_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    alloc_schema.ensure(store)
    refusals_schema.ensure(store)
    operations_ensure(store)
    return store


def _attest_unit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unit_name: str) -> None:
    """Point identity.attested_unit at real tmp_path cgroup/ns files for `unit_name`."""
    cg = tmp_path / f"{unit_name}.cgroup"
    cg.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    ns = tmp_path / f"{unit_name}.ns"
    if ns.exists() or ns.is_symlink():
        ns.unlink()
    ns.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)


def _patch_process(monkeypatch: pytest.MonkeyPatch, verdict_by_pid: dict[int | None, str]) -> None:
    def _fake_read_process(pid: int | None, pid_start: Any, boot_id: Any) -> str:
        return verdict_by_pid.get(pid, "not known")

    monkeypatch.setattr(room_mod, "read_process", _fake_read_process)
    monkeypatch.setattr(sessions_mod, "read_process", _fake_read_process)


def _seed_purged(store: Store, sid: str, *, engine: str = "opencode") -> None:
    with store.write("purge") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO purges (target, engine, state, members_json) VALUES (?, ?, 'purged', '[]')",
            (sid, engine),
        )


def _seed_session_row(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "standing",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    generation: int | None = None,
    live_state: str = "running",
    stop_act_generation: int | None = None,
    started_by_job: str | None = None,
    program: str | None = None,
    now: float = _NOW,
) -> None:
    eff_gen = generation if generation is not None else (1 if engine in ("claude", "antigravity") else None)
    eff_stop_gen = (
        stop_act_generation
        if stop_act_generation is not None
        else (eff_gen if live_state == "stopped" and engine in ("claude", "antigravity") else None)
    )
    eff_boot = boot_id if boot_id is not None else ("boot-test-1" if engine in ("claude", "antigravity") else None)
    eff_bind = _CC_BINDING_SHA256 if engine in ("claude", "antigravity") else None
    eff_run_dir = "/tmp/test-run" if engine in ("claude", "antigravity") else None
    eff_cwd = str(REPO_ROOT) if engine in ("claude", "antigravity") else None
    eff_effort = "high" if engine in ("claude", "antigravity") else None
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, live_state, stop_act_generation, last_activity_at,
                engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, ?, NULL, NULL, ?,
                NULL, ?, NULL, NULL,
                ?, ?, ?, ?, ?,
                NULL, NULL, ?, ?, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                ?, ?, ?, ?, ?,
                NULL, ?, NULL, ?, ?, ?, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (
                sid,
                engine,
                program,
                role,
                "anthropic/claude-opus-5-5" if engine == "claude" else "openai/gpt-6-sol",
                eff_gen,
                pid,
                pid_start,
                eff_boot,
                eff_bind,
                seat,
                seat_number,
                holds_seat,
                now,
                started_by_job,
                live_state,
                eff_stop_gen,
                now,
                "program" if program else "freestanding",
                eff_run_dir,
                eff_cwd,
                eff_effort,
            ),
        )


def _seed_primary(store: Store, sid: str = "mgr-primary-1", *, number: int = 420) -> dict[str, str]:
    _seed_session_row(
        store,
        sid,
        engine="claude",
        role="manager",
        seat="role:primary",
        seat_number=number,
        holds_seat=1,
        pid=1001,
        pid_start=10010,
    )
    return _cc_env(sid)


def _seed_program(store: Store, prog_id: str, *, kind: str = "full", lifecycle: str = "open") -> None:
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle) "
            "VALUES (?, ?, 'Unit8 Test Program', ?, 'mgr-primary-1', '[]', ?)",
            (prog_id, kind, _NOW, lifecycle),
        )


def _opencode_choice(*_args: Any, **_kwargs: Any) -> SeatChoice:
    return SeatChoice(
        agent=None,
        model="openai/gpt-6-sol",
        variant="high",
        pool=None,
        pool_read=None,
        passed_over=(),
        ladder="inbox_agent",
        rung="r1",
    )


def _claude_choice(*_args: Any, **_kwargs: Any) -> SeatChoice:
    return SeatChoice(
        agent="quick-opus55-max",
        model="anthropic/claude-opus-5-5",
        variant="max",
        pool=None,
        pool_read=None,
        passed_over=(),
        ladder="desk_dispatcher",
        rung="r1",
    )


# ------------------------------------------------------------------ 1. Locked recovery predicate & attestation


def test_recover_eligible_unheld_closed_gone_holds_alive_not_known(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Covers unattested refusal, unheld, stopped by an act, process_gone (+ N-7), alive, OpenCode, and not known."""
    store = _make_store()
    room = Room(store)
    _seed_primary(store)

    # Unattested caller (missing cgroup file) refuses not_attested.
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", tmp_path / "missing.cgroup")
    with pytest.raises(oc_standing.StandingError) as exc_unattested:
        oc_standing.recover(store=store, room=room, env={}, catalog=_CATALOG)
    assert exc_unattested.value.code == "not_attested"

    # Wrong attested unit refuses no_authority.
    _attest_unit(monkeypatch, tmp_path, "oc-check-in.service")
    with pytest.raises(oc_standing.StandingError) as exc_wrong_unit:
        oc_standing.recover(store=store, room=room, env={}, catalog=_CATALOG)
    assert exc_wrong_unit.value.code == "no_authority"

    # Attest sole recovery owner job:oc-standing-recover.
    _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")
    with pytest.raises(oc_standing.StandingError) as exc_primary:
        oc_standing.recover(role="primary", store=store, room=room, env={}, catalog=_CATALOG)
    assert exc_primary.value.code == "not_recoverable"

    # Seed roles:
    # - inbox: unclosed OpenCode holder (ALWAYS held: not known)
    # - desk: Claude holder with process='gone' (eligible: process_gone; predecessor stays unclosed per N-7)
    # - allocator: previously seated (#3), currently unheld (eligible: unheld)
    _seed_session_row(
        store,
        "oc-inbox-1",
        engine="opencode",
        seat="role:inbox",
        seat_number=10,
        holds_seat=1,
    )
    _seed_session_row(
        store,
        "cc-desk-gone",
        engine="claude",
        seat="role:desk",
        seat_number=20,
        holds_seat=1,
        pid=2001,
        pid_start=20010,
    )
    # Give cc-desk-gone its own live deadline so N-7 proves recover leaves it intact.
    with store.write(("state", "supervision")) as tx:
        from engine.supervision.deadlines import Deadlines

        Deadlines.issue(
            tx,
            "cc-desk-gone",
            _NOW + 1800.0,
            "seed desk deadline",
            ctx=_f5_ctx(),
            sender="claude-host",
            now=_NOW,
        )
    _seed_session_row(
        store,
        "oc-alloc-prev",
        engine="opencode",
        seat="role:allocator",
        seat_number=3,
        holds_seat=0,
        live_state="stopped",
    )
    _patch_process(monkeypatch, {2001: "gone"})

    created_seq = iter(["oc-new-desk", "oc-new-alloc", "oc-new-closed"])
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": next(created_seq)})
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: None)

    res = oc_standing.recover(
        store=store,
        room=room,
        env={},
        now=_NOW + 10.0,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
    )
    assert res["failed"] is False
    by_role = {item["role"]: item for item in res["outcomes"]}

    # OpenCode unclosed holder stays held (not known).
    assert by_role["inbox"]["status"] == "held"
    assert by_role["inbox"]["reason"] == "not known"
    assert by_role["inbox"]["detail"] == "opencode_holder_unclosed"
    assert room.seat("role:inbox")["data"]["holder"] == "oc-inbox-1"

    # Claude process_gone replaced; N-7 leaves cc-desk-gone unmarked while X2 retires its waiting deadline ('retired').
    assert by_role["desk"]["status"] == "recovered"
    assert by_role["desk"]["reason"] == "process_gone"
    assert by_role["desk"]["session"] == "oc-new-desk"
    assert by_role["desk"]["seat_number"] == 21
    old_desk = room.session("cc-desk-gone", live=False)["data"]
    assert old_desk["live_state"] == "running"
    assert old_desk["ended_by_act"] is False
    assert old_desk["holds_seat"] == 0
    old_desk_dl = room.deadline("cc-desk-gone")["data"]
    assert old_desk_dl["message"]["state"] == "returned"
    assert old_desk_dl["message"]["returned_why"] == "retired"
    notice_desk = room.message_by_key("standing-recover:role:desk:21")["data"]
    assert "process_gone" in notice_desk["body"]
    assert "oc.sh seat close cc-desk-gone" in notice_desk["body"]

    # Unheld allocator recovered as #4.
    assert by_role["allocator"]["status"] == "recovered"
    assert by_role["allocator"]["reason"] == "unheld"
    assert by_role["allocator"]["session"] == "oc-new-alloc"
    assert by_role["allocator"]["seat_number"] == 4

    # Act-stopped OpenCode inbox holder is NOT replaced (mail wakes it: noop/stopped, §5.4).
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET live_state = 'stopped', stop_act_generation = 0 WHERE id = 'oc-inbox-1'")
    res_stopped = oc_standing.recover(
        role="inbox",
        store=store,
        room=room,
        env={},
        now=_NOW + 25.0,
        catalog=_CATALOG,
        choose_seat_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("stopped holder wakes on mail")),
    )
    assert res_stopped["failed"] is False
    assert res_stopped["outcomes"][0]["status"] == "noop"
    assert res_stopped["outcomes"][0]["reason"] == "stopped"

    # Purged OpenCode inbox holder becomes eligible and is recovered as #11.
    _seed_purged(store, "oc-inbox-1", engine="opencode")
    res2 = oc_standing.recover(
        role="inbox",
        store=store,
        room=room,
        env={},
        now=_NOW + 30.0,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
    )
    assert res2["failed"] is False
    assert res2["outcomes"][0]["status"] == "recovered"
    assert res2["outcomes"][0]["reason"] == "session_deleted"
    assert res2["outcomes"][0]["session"] == "oc-new-closed"
    assert res2["outcomes"][0]["seat_number"] == 11

    # Claude alive -> noop; Claude not known -> held (zero spawns).
    _seed_session_row(
        store,
        "cc-desk-alive",
        engine="claude",
        seat="role:desk",
        seat_number=22,
        holds_seat=0,
        pid=2002,
        pid_start=20020,
    )
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'oc-new-desk'")
        tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-desk-alive'")
    _patch_process(monkeypatch, {2002: "alive"})
    res_alive = oc_standing.recover(
        role="desk",
        store=store,
        room=room,
        env={},
        now=_NOW + 40.0,
        catalog=_CATALOG,
        choose_seat_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start")),
    )
    assert res_alive["failed"] is False
    assert res_alive["outcomes"][0]["status"] == "noop"
    assert res_alive["outcomes"][0]["reason"] == "alive"

    _patch_process(monkeypatch, {2002: "not known"})
    res_unknown = oc_standing.recover(
        role="desk",
        store=store,
        room=room,
        env={},
        now=_NOW + 50.0,
        catalog=_CATALOG,
        choose_seat_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start")),
    )
    assert res_unknown["failed"] is False
    assert res_unknown["outcomes"][0]["status"] == "held"
    assert res_unknown["outcomes"][0]["reason"] == "not known"


# ------------------------------------------------------------------ 2. Locked never_seated refusal


def test_recover_refuses_never_seated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Both --dry-run and live recover refuse never_seated (even with a crashed seat_number=NULL row) before spawn."""
    store = _make_store()
    room = Room(store)
    _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")

    # Seed a crashed start row with seat='role:inbox' and seat_number=NULL: seat is still never seated.
    _seed_session_row(store, "oc-crashed-start", engine="opencode", seat="role:inbox", seat_number=None, holds_seat=0)

    def _forbid_start(*_a: Any, **_kw: Any) -> str:
        raise AssertionError("recover must not start a session when never_seated")

    for dry in (True, False):
        res = oc_standing.recover(
            role="inbox",
            dry_run=dry,
            store=store,
            room=room,
            env={},
            catalog=_CATALOG,
            start_session_fn=_forbid_start,
        )
        assert res["failed"] is True
        item = res["outcomes"][0]
        assert item["status"] == "refused"
        assert item["code"] == "never_seated"
        assert "oc.sh standing hand-over inbox --number N" in item["message"]

    # CLI exits non-zero (EXIT_REFUSED).
    rc = oc_standing.main(["recover", "--role", "desk"], store=store, room=room, env={}, catalog=_CATALOG)
    assert rc == oc_standing.EXIT_REFUSED


# ------------------------------------------------------------------ 3. Locked two-tx seating, first_input, deadline, carries, notice


def test_recover_seating_writes_first_input_once_and_deadline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Tx 1 writes row + deadline:1; Tx 2 binds case 5 with bind: key, no duplicate deadline, carries uncovered mail, and Act 2 notices primary."""
    store = _make_store()
    room = Room(store)
    _seed_primary(store)
    _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")

    # Seed purged inbox holder #7 with one uncovered seat-addressed passed message.
    _seed_session_row(
        store,
        "oc-inbox-7",
        engine="opencode",
        seat="role:inbox",
        seat_number=7,
        holds_seat=1,
        live_state="stopped",
    )
    _seed_purged(store, "oc-inbox-7", engine="opencode")
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, delivery, record, reply_to, supersedes, carry_of,
                wake, state, created_at, passed_at, passed_to, passed_seq, claims, returned_why, door
            ) VALUES (
                'work:inbox:uncovered-1', 'steer', 'mgr-primary-1', 'role:inbox',
                'uncovered inbox work', 'steer', NULL, NULL, NULL, NULL,
                'now', 'passed', ?, ?, 'oc-inbox-7', 1, 1, NULL, NULL
            )""",
            (_NOW - 20.0, _NOW - 15.0),
        )

    monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "oc-inbox-8"})
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: None)

    res = oc_standing.recover(
        role="inbox",
        store=store,
        room=room,
        env={},
        now=_NOW,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
    )
    assert res["failed"] is False
    out = res["outcomes"][0]
    assert out["status"] == "recovered"
    assert out["session"] == "oc-inbox-8"
    assert out["seat_number"] == 8
    assert len(out["carries"]) == 1

    # Verify Tx 1 started_by_job + Tx 2 seat bind & single first_input.
    srow = room.session("oc-inbox-8", live=False)["data"]
    assert srow["holds_seat"] == 1
    assert srow["seat"] == "role:inbox"
    assert srow["seat_number"] == 8
    assert srow["started_by_job"] == "job:oc-standing-recover"

    first_msg = room.message_by_key("bind:role:inbox:8")["data"]
    assert first_msg["to"] == "oc-inbox-8"
    assert first_msg["sender"] == "job:oc-standing-recover"
    assert "oc.sh checkin" in first_msg["body"]
    assert srow["seat_input"] == first_msg["id"]

    # F5 X1 wrote deadline:oc-inbox-8:1 in Tx 1; F5 X2 preserved it (zero duplicate deadline:2).
    dl = room.deadline("oc-inbox-8")["data"]
    assert dl["deadline_n"] == 1
    assert dl["message"]["key"] == "deadline:oc-inbox-8:1"
    assert dl["message"]["to"] == "role:primary"
    assert dl["message"]["state"] == "waiting"
    dl_rows = store.read("SELECT key FROM messages WHERE key LIKE 'deadline:oc-inbox-8:%'")
    assert [r["key"] for r in dl_rows] == ["deadline:oc-inbox-8:1"]

    # Carried message points to role:inbox and carries original uncovered item.
    carry_msg = room.message(out["carries"][0])["data"]
    assert carry_msg["kind"] == "carry"
    assert carry_msg["to"] == "role:inbox"

    # Act 2 notice to role:primary keyed standing-recover:role:inbox:8 is idempotent on repeat send.
    notice = room.message_by_key("standing-recover:role:inbox:8")["data"]
    assert notice["to"] == "role:primary"
    assert notice["kind"] == "notice"
    assert notice["sender"] == "job:oc-standing-recover"
    assert "oc-inbox-8 seated as Inbox-8" in notice["body"]
    dup_msg, dup_created = Mail(store).send(
        kind="notice",
        to="role:primary",
        key="standing-recover:role:inbox:8",
        body=notice["body"],
        delivery="steer",
        attested_actor=True,
        act="notice",
        env={},
        now=_NOW + 1.0,
    )
    assert dup_created is False
    assert dup_msg["id"] == notice["id"]

    # Also verify real Claude sessions.start(..., attested_job_start=True) + X-4 close seam with injected host.
    oc_cfg = tmp_path / ".oc_config.json"
    oc_cfg.write_text(
        json.dumps({"claude_quota_seven_day": 0.9, "claude_seat_cap": 10}),
        encoding="utf-8",
    )
    monkeypatch.setattr(login_fillers, "DEFAULT_OC_CONFIG_PATH", oc_cfg)
    with store.write(start_write_modules()) as tx:
        sessions.start(
            tx,
            core_row={
                "id": "cc-recover-started-1",
                "engine": "claude",
                "program": None,
                "program_kind": "freestanding",
                "socket": None,
                "parent": None,
                "role": "standing",
                "requested_model": "anthropic/claude-opus-5-5",
                "generation": 1,
                "boot_id": "boot-1",
                "binding_sha256": "b" * 64,
                "run_dir": "/tmp/run-cc",
                "cwd": str(REPO_ROOT),
                "effort": "max",
                "seat": "role:desk",
                "close_on_done": 0,
            },
            start_args={"role": "standing", "row": "MGR_TOOL", "auto_resume_on_mail": 0},
            preflight=_CLAUDE_PREFLIGHT,
            catalog=_CATALOG,
            env={},
            attested_job_start=True,
            now=_NOW,
        )
    assert room.session("cc-recover-started-1", live=False)["data"]["started_by_job"] == "job:oc-standing-recover"
    host_calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeHost:
        def call(self, verb: str, **params: Any) -> dict[str, Any]:
            host_calls.append((verb, params))
            return {
                "status": "already_absent",
                "code": None,
                "reason": "close",
                "pids": [],
                "scope": "identity_carrying_only",
                "detail": "already_absent (test fixture)",
                "unknown_proc_entries": [],
            }

    close_res = oc_seat.stop_session(
        "cc-recover-started-1",
        store=store,
        room=room,
        host=_FakeHost(),
        env={},
        attested_actor=True,
    )
    assert close_res["changed"] is True
    assert close_res["status"] == "stopped"
    stopped_cc = room.session("cc-recover-started-1", live=False)["data"]
    assert stopped_cc["live_state"] == "stopped"
    assert stopped_cc["ended_by_act"] is True
    # Lifecycle [ap:40QKKD] rev 5 §5.5: X22 retires the waiting deadline ring (returned_why='retired') on an
    # act-stop that owes no work, so the stopped one-shot leaves no orphaned O22 alarm armed.
    stopped_dl = room.deadline("cc-recover-started-1")["data"]["message"]
    assert (stopped_dl["state"], stopped_dl["returned_why"]) == ("returned", "retired")
    assert host_calls == [("close_session", {
        "session_id": "cc-recover-started-1", "generation": 1, "stop_id": close_res["stop_id"],
    })]


# ------------------------------------------------------------------ 4. Locked X-4 starter close on Tx 2 CAS/stand-down refusal


def test_recover_closes_its_start_on_cas_loss(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """When holder changes or stand-down lands between Tx 1 and Tx 2, Tx 2 rolls back and S_new is stopped via stop_session."""
    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store)
    _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")

    _seed_session_row(
        store,
        "oc-inbox-1",
        engine="opencode",
        seat="role:inbox",
        seat_number=1,
        holds_seat=1,
        live_state="stopped",
    )
    _seed_purged(store, "oc-inbox-1", engine="opencode")
    interrupted: list[str] = []
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: interrupted.append(sid))

    # Case A: holder changes between Tx 1 and Tx 2 -> holder_changed -> S_new stopped by job:oc-standing-recover.
    def _start_then_race_holder(**kwargs: Any) -> str:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "oc-loser-1"})
        sid = oc_seat._start_engine_session(**kwargs)
        # Concurrent winner takes role:inbox as #2 before recover's Tx 2.
        _seed_session_row(store, "oc-winner-2", engine="opencode", seat="role:inbox", seat_number=2, holds_seat=0)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'oc-inbox-1'")
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'oc-winner-2'")
        return sid

    res_a = oc_standing.recover(
        role="inbox",
        store=store,
        room=room,
        env={},
        now=_NOW,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
        start_session_fn=_start_then_race_holder,
    )
    assert res_a["failed"] is True
    out_a = res_a["outcomes"][0]
    assert out_a["status"] == "refused"
    assert out_a["code"] == "holder_changed"
    assert out_a["closed_new_session"] == "oc-loser-1"
    loser_a = room.session("oc-loser-1", live=False)["data"]
    assert loser_a["holds_seat"] == 0
    assert loser_a["live_state"] == "stopped"
    assert loser_a["ended_by_act"] is True
    # Lifecycle [ap:40QKKD] rev 5 §5.5: a failed Tx 2's rolled-back start owes nothing, so X22 retires its deadline.
    loser_a_dl = room.deadline("oc-loser-1")["data"]["message"]
    assert (loser_a_dl["state"], loser_a_dl["returned_why"]) == ("returned", "retired")
    assert "oc-loser-1" in interrupted

    # Case B: stand-down lands between Tx 1 and Tx 2 -> Tx 2 recheck refuses stood_down -> S_new stopped via stop_session.
    _seed_session_row(
        store,
        "oc-alloc-5",
        engine="opencode",
        seat="role:allocator",
        seat_number=5,
        holds_seat=1,
        live_state="stopped",
    )
    _seed_purged(store, "oc-alloc-5", engine="opencode")

    def _start_then_stand_down(**kwargs: Any) -> str:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "oc-loser-2"})
        sid = oc_seat._start_engine_session(**kwargs)
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO standing_stand_downs (seat, seat_number, stood_down_at, stood_down_by) "
                "VALUES ('role:allocator', 5, ?, 'mgr-primary-1')",
                (_NOW,),
            )
        return sid

    rc_b = oc_standing.main(
        ["recover", "--role", "allocator"],
        store=store,
        room=room,
        env={},
        now=_NOW + 1.0,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
        start_session_fn=_start_then_stand_down,
    )
    assert rc_b == oc_standing.EXIT_REFUSED
    loser_b = room.session("oc-loser-2", live=False)["data"]
    assert loser_b["holds_seat"] == 0
    assert loser_b["live_state"] == "stopped"
    assert loser_b["ended_by_act"] is True
    # Lifecycle [ap:40QKKD] rev 5 §5.5: a failed Tx 2's rolled-back start owes nothing, so X22 retires its deadline.
    loser_b_dl = room.deadline("oc-loser-2")["data"]["message"]
    assert (loser_b_dl["state"], loser_b_dl["returned_why"]) == ("returned", "retired")
    assert "oc-loser-2" in interrupted
    assert primary_env  # keep primary fixture referenced


# ------------------------------------------------------------------ 5. Locked stand-down holds & manual hand-over supersedes


def test_recover_holds_stood_down_seat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """stop -> recover holds stood_down (even with act-stop set); unheld also holds; manual hand-over supersedes."""
    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store)
    _seed_session_row(store, "oc-inbox-1", engine="opencode", seat="role:inbox", seat_number=1, holds_seat=1)
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: None)

    # Primary stands down inbox (#1). Note live_state='stopped' while holds_seat stays 1!
    oc_standing.stop("inbox", store=store, room=room, env=primary_env, now=_NOW, stop_engine_fn=lambda *a, **k: None)
    stopped_row = room.session("oc-inbox-1", live=False)["data"]
    assert stopped_row["live_state"] == "stopped"
    assert stopped_row["ended_by_act"] is True
    assert stopped_row["holds_seat"] == 1

    # Recover MUST check stand-down before holder state and hold stood_down.
    _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")
    res1 = oc_standing.recover(
        role="inbox",
        store=store,
        room=room,
        env={},
        now=_NOW + 10.0,
        catalog=_CATALOG,
        start_session_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start while stood down")),
    )
    assert res1["failed"] is False
    assert res1["outcomes"][0]["status"] == "held"
    assert res1["outcomes"][0]["reason"] == "stood_down"
    assert res1["outcomes"][0]["seat_number"] == 1

    # Even if seat becomes unheld while latest seat_number == 1, stand-down still holds.
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'oc-inbox-1'")
    res2 = oc_standing.recover(
        role="inbox",
        store=store,
        room=room,
        env={},
        now=_NOW + 20.0,
        catalog=_CATALOG,
        start_session_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start while stood down")),
    )
    assert res2["failed"] is False
    assert res2["outcomes"][0]["status"] == "held"
    assert res2["outcomes"][0]["reason"] == "stood_down"

    # Manual hand-over seats #2, superseding the #1 stand-down without deleting the table row.
    _seed_session_row(store, "oc-inbox-2", engine="opencode")
    ho = oc_standing.hand_over(
        "inbox",
        to="oc-inbox-2",
        store=store,
        room=room,
        env=primary_env,
        now=_NOW + 30.0,
        catalog=_CATALOG,
    )
    assert ho["seat_number"] == 2
    assert room.standing_stand_down("role:inbox")["data"]["seat_number"] == 1

    # Purging oc-inbox-2 (#2) allows recover to re-seat as #3!
    _seed_purged(store, "oc-inbox-2", engine="opencode")
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'oc-inbox-2'")
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "oc-inbox-3"})
    res3 = oc_standing.recover(
        role="inbox",
        store=store,
        room=room,
        env={},
        now=_NOW + 50.0,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
    )
    assert res3["failed"] is False
    assert res3["outcomes"][0]["status"] == "recovered"
    assert res3["outcomes"][0]["session"] == "oc-inbox-3"
    assert res3["outcomes"][0]["seat_number"] == 3


# ------------------------------------------------------------------ 6. Locked guarded stop & stand-down


def test_stop_guarded_close_records_stand_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """stop attests primary or seat holder, runs atomic O0 stand_down_standing_seat + I-8 stop, and refuses unauthorized/primary/unheld."""
    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store)
    _seed_session_row(store, "oc-other-1", engine="opencode", role="worker")
    _seed_session_row(store, "cc-desk-1", engine="claude", seat="role:desk", seat_number=4, holds_seat=1, pid=401, pid_start=4010)
    with store.write(("state", "supervision")) as tx:
        from engine.supervision.deadlines import Deadlines

        Deadlines.issue(tx, "cc-desk-1", _NOW + 1800.0, "desk start", ctx=_f5_ctx(), sender="claude-host", now=_NOW)

    # Refuses primary role.
    with pytest.raises(oc_standing.StandingError) as exc_prim:
        oc_standing.stop("primary", store=store, room=room, env=primary_env, now=_NOW)
    assert exc_prim.value.code == "cannot_stand_down_primary"

    # Refuses unheld role with EXIT_UNHELD.
    with pytest.raises(oc_standing.StandingError) as exc_unheld:
        oc_standing.stop("allocator", store=store, room=room, env=primary_env, now=_NOW)
    assert exc_unheld.value.code == "unheld"
    assert exc_unheld.value.exit_code == oc_standing.EXIT_UNHELD

    # Refuses unrelated non-holder caller with no_authority.
    with pytest.raises(oc_standing.StandingError) as exc_auth:
        oc_standing.stop("desk", store=store, room=room, env={"OPENCODE_SESSION_ID": "oc-other-1"}, now=_NOW)
    assert exc_auth.value.code == "no_authority"

    # Seat holder itself (or primary) succeeds atomically and invokes engine stop.
    stopped_engines: list[tuple[str, str, Any]] = []
    res = oc_standing.stop(
        "desk",
        store=store,
        room=room,
        env=_cc_env("cc-desk-1"),
        now=_NOW + 5.0,
        stop_engine_fn=lambda eng, sid, gen, **_kw: stopped_engines.append((eng, sid, gen)),
    )
    assert res["seat"] == "role:desk"
    assert res["holder"] == "cc-desk-1"
    assert res["seat_number"] == 4
    assert stopped_engines == [("claude", "cc-desk-1", 1)]
    stopped_desk = room.session("cc-desk-1", live=False)["data"]
    assert stopped_desk["live_state"] == "stopped"
    assert stopped_desk["ended_by_act"] is True
    # Lifecycle [ap:40QKKD] rev 5 §5.5: the stand-down's act-stop owes no work, so X22 retires the deadline ring.
    stopped_dl = room.deadline("cc-desk-1")["data"]["message"]
    assert (stopped_dl["state"], stopped_dl["returned_why"]) == ("returned", "retired")
    sd = room.standing_stand_down("role:desk")["data"]
    assert sd["seat_number"] == 4
    assert sd["stood_down_by"] == "cc-desk-1"


# ------------------------------------------------------------------ 7. Locked wait-on primary-only, clear, X5 done, X7 seal


def test_wait_on_primary_only_cleared_by_clear_or_done() -> None:
    """wait-on admits role:primary only; lead halted/failed/done stops preserve it; primary --clear or primary/app seal (X7) clears it."""
    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store)
    _seed_session_row(store, "oc-worker-1", engine="opencode", role="worker")
    _seed_program(store, "[ap:PROG1]")
    _seed_program(store, "[ap:PROG2]")
    _seed_program(store, "[ap:PROG3]")

    # Non-primary refused no_authority.
    with pytest.raises(oc_standing.StandingError) as exc_auth:
        oc_standing.wait_on("[ap:PROG1]", store=store, room=room, env={"OPENCODE_SESSION_ID": "oc-worker-1"}, now=_NOW)
    assert exc_auth.value.code == "no_authority"

    # --clear without program refuses invalid_argument (exit 2).
    with pytest.raises(oc_standing.StandingError) as exc_cli:
        oc_standing.wait_on(None, clear=True, store=store, room=room, env=primary_env, now=_NOW)
    assert exc_cli.value.code == "invalid_argument"
    assert exc_cli.value.exit_code == oc_standing.EXIT_CLI

    # Primary sets all three programs.
    res = oc_standing.wait_on("[ap:PROG1]", store=store, room=room, env=primary_env, now=_NOW)
    assert res["operation"] == "set"
    assert [w["program"] for w in res["waits"]] == ["[ap:PROG1]"]
    assert "at-once delivery deferred" in oc_standing.waits_line(res["waits"])
    oc_standing.wait_on("[ap:PROG2]", store=store, room=room, env=primary_env, now=_NOW + 1.0)
    oc_standing.wait_on("[ap:PROG3]", store=store, room=room, env=primary_env, now=_NOW + 2.0)

    # --clear removes [ap:PROG1].
    cleared = oc_standing.wait_on("[ap:PROG1]", clear=True, store=store, room=room, env=primary_env, now=_NOW + 3.0)
    assert cleared["action"]["cleared"] is True
    assert [w["program"] for w in cleared["waits"]] == ["[ap:PROG2]", "[ap:PROG3]"]

    # Program lead halted/failed/done stops all preserve [ap:PROG2] (F8 X5 never deletes program_waits).
    _seed_session_row(
        store,
        "cc-lead-2",
        engine="claude",
        role="conductor",
        program="[ap:PROG2]",
        seat="program:[ap:PROG2]",
        seat_number=1,
        holds_seat=1,
    )
    with store.write("state") as tx:
        for seq in (1, 2, 3):
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, delivery, record, reply_to, supersedes, carry_of,
                    wake, state, created_at, passed_at, passed_to, passed_seq, claims, returned_why, door
                ) VALUES (
                    ?, 'steer', 'mgr-primary-1', 'cc-lead-2', 'step', 'steer', NULL, NULL, NULL, NULL,
                    'now', 'passed', ?, ?, 'cc-lead-2', ?, 1, NULL, NULL
                )""",
                (f"m-prog2-{seq}", _NOW + seq, _NOW + seq, seq),
            )
    mids = [r["id"] for r in store.read("SELECT id FROM messages WHERE key LIKE 'm-prog2-%' ORDER BY passed_seq ASC")]
    lead_env = _cc_env("cc-lead-2")

    sessions.stop(store, caller="cc-lead-2", covers=mids[0], kind="halted", env=lead_env, now=_NOW + 10.0)
    assert room.program_wait("[ap:PROG2]")["ok"] is True

    sessions.stop(store, caller="cc-lead-2", covers=mids[1], kind="failed", env=lead_env, now=_NOW + 11.0)
    assert room.program_wait("[ap:PROG2]")["ok"] is True

    sessions.stop(store, caller="cc-lead-2", covers=mids[2], kind="done", env=lead_env, now=_NOW + 12.0)
    assert room.program_wait("[ap:PROG2]")["ok"] is True

    # Primary seal clears [ap:PROG3] via F8 X7.
    with store.write(seal_write_modules()) as tx:
        programs.seal(tx, id="[ap:PROG3]", caller="mgr-primary-1", env=primary_env, now=_NOW + 15.0)
    assert room.program_wait("[ap:PROG3]")["error"]["code"] == "not_found"

    # [ap:PROG2] stays visible until role:primary explicitly clears it.
    still_waiting = oc_standing.wait_on(None, store=store, room=room)
    assert [w["program"] for w in still_waiting["waits"]] == ["[ap:PROG2]"]

    cleared2 = oc_standing.wait_on("[ap:PROG2]", clear=True, store=store, room=room, env=primary_env, now=_NOW + 16.0)
    assert cleared2["action"]["cleared"] is True

    final_list = oc_standing.wait_on(None, store=store, room=room)
    assert final_list["waits"] == []
    assert "no program" in oc_standing.waits_line(final_list["waits"])


# ------------------------------------------------------------------ 8. Locked cut verbs & legacy seams absent


def test_cut_verbs_absent() -> None:
    """Parser rejects all retired verbs; oc_standing has zero legacy imports, prefix sniffing, sleeps, or env overrides."""
    parser = oc_standing.build_parser()
    for retired in ("ensure", "health", "done", "ack", "migrate", "delivery", "items", "item", "watch"):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args([retired])
        assert exc.value.code == 2

    for removed_sym in (
        "ensure",
        "ensure_result",
        "readiness",
        "wait_ready",
        "_seats_with_mail",
        "caller_session",
        "read_session",
        "boot_time",
        "watch_verb",
        "migrate",
        "reading_json",
    ):
        assert not hasattr(oc_standing, removed_sym), f"retired symbol {removed_sym} still present"

    src = (SCRIPTS_DIR / "oc_standing.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for forbidden_prefix in (
        "engine.seats",
        "engine.meta",
        "engine.switchboard",
        "oc_common",
        "oc_agy",
        "oc_inbox_agent",
        "oc_allocator_agent",
    ):
        assert not any(mod == forbidden_prefix or mod.startswith(f"{forbidden_prefix}.") for mod in imported), (
            f"forbidden import matching {forbidden_prefix} found in {sorted(imported)}"
        )

    for forbidden_text in (
        "OC_STANDING_ROLES",
        "activity-YYYY-MM.jsonl",
        "time.sleep",
        "timeout=",
        "agy-",
        "~/.local",
    ):
        assert forbidden_text not in src, f"forbidden pattern {forbidden_text!r} found in oc_standing.py"


# ------------------------------------------------------------------ 9. Locked seating deadline renewal & M1 checkin


def test_seating_renews_largest_n_deadline_with_supersedes() -> None:
    """hand-over --to S renews largest n via F5 X2 when S holds no live deadline, preserves live deadline, and M1 oc_ring.checkin renews + stamps last_checkin_at."""
    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store)

    # Seed S with an already-passed deadline:S:1 (no live waiting deadline).
    _seed_session_row(store, "oc-adopt-1", engine="opencode", role="standing")
    with store.write(("state", "supervision")) as tx:
        from engine.supervision.deadlines import Deadlines

        dl1 = Deadlines.issue(tx, "oc-adopt-1", _NOW - 60.0, "prior start", ctx=_f5_ctx(), sender="mgr-primary-1", now=_NOW - 100.0)
        tx.execute("UPDATE messages SET state = 'passed', passed_at = ? WHERE id = ?", (_NOW - 50.0, dl1["deadline_id"]))

    # Seating oc-adopt-1 onto role:inbox (#1) triggers F5 X2 issuing deadline:oc-adopt-1:2 superseding dl1.
    ho1 = oc_standing.hand_over(
        "inbox",
        to="oc-adopt-1",
        number=1,
        store=store,
        room=room,
        env=primary_env,
        now=_NOW,
        catalog=_CATALOG,
    )
    assert ho1["seat_number"] == 1
    dl_after_seat = room.deadline("oc-adopt-1")["data"]
    assert dl_after_seat["deadline_n"] == 2
    assert dl_after_seat["message"]["key"] == "deadline:oc-adopt-1:2"
    assert dl_after_seat["message"]["supersedes"] == dl1["deadline_id"]
    assert dl_after_seat["message"]["state"] == "waiting"

    # Re-seating a session that ALREADY holds a live deadline keeps it untouched (no duplicate n+1),
    # and hand-over closes the outgoing holder atomically + stops its engine via I-8.
    stopped_outgoing: list[tuple[str, str, int | None]] = []
    _seed_session_row(store, "oc-adopt-2", engine="opencode", role="standing")
    with store.write(("state", "supervision")) as tx:
        from engine.supervision.deadlines import Deadlines

        live_dl = Deadlines.issue(tx, "oc-adopt-2", _NOW + 1800.0, "live start", ctx=_f5_ctx(), sender="mgr-primary-1", now=_NOW)
    ho2 = oc_standing.hand_over(
        "inbox",
        to="oc-adopt-2",
        store=store,
        room=room,
        env=primary_env,
        now=_NOW + 5.0,
        catalog=_CATALOG,
        stop_engine_fn=lambda eng, sid, gen, **_kw: stopped_outgoing.append((eng, sid, gen)),
    )
    assert ho2["seat_number"] == 2
    assert ho2["previous"] == "oc-adopt-1"
    prev_sess = room.session("oc-adopt-1", live=False)["data"]
    assert prev_sess["live_state"] == "stopped"
    assert prev_sess["ended_by_act"] is True
    assert prev_sess["holds_seat"] is False
    assert room.deadline("oc-adopt-1")["data"]["message"]["state"] == "returned"
    assert room.deadline("oc-adopt-1")["data"]["message"]["returned_why"] == "retired"
    assert stopped_outgoing == [("opencode", "oc-adopt-1", None)]
    dl_kept = room.deadline("oc-adopt-2")["data"]
    assert dl_kept["deadline_n"] == 1
    assert dl_kept["deadline_id"] == live_dl["deadline_id"]

    # M1 oc_ring.checkin renews oc-adopt-2's deadline to n=2 superseding live_dl and stamps last_checkin_at.
    ci = oc_ring.checkin(
        store,
        env={"OPENCODE_SESSION_ID": "oc-adopt-2"},
        now=_NOW + 60.0,
    )
    assert ci["deadline_n"] == 2
    assert ci["key"] == "deadline:oc-adopt-2:2"
    assert ci["supersedes"] == live_dl["deadline_id"]
    assert ci["last_checkin_at"] == _NOW + 60.0
    dl_renewed = room.deadline("oc-adopt-2")["data"]
    assert dl_renewed["deadline_n"] == 2
    assert dl_renewed["last_checkin_at"] == _NOW + 60.0
    assert dl_renewed["message"]["state"] == "waiting"
    assert dl_renewed["message"]["supersedes"] == live_dl["deadline_id"]
    assert dl_renewed["deadline_id"] != live_dl["deadline_id"]


# ------------------------------------------------------------------ 10. Locked check-in job


def test_check_in_job_sends_one_keyed_notice_per_invocation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Scheduled jobs send keyed context and handover reminders while preserving duties, attestation and idempotency."""
    store = _make_store()
    room = Room(store)

    # Unattested refuses not_attested.
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", tmp_path / "missing.cgroup")
    with pytest.raises(oc_standing.StandingError) as exc_un:
        oc_standing.check_in(store=store, env={"INVOCATION_ID": "inv-0"}, now=_NOW)
    assert exc_un.value.code == "not_attested"

    # Wrong attested unit refuses no_authority.
    _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")
    with pytest.raises(oc_standing.StandingError) as exc_wrong:
        oc_standing.check_in(store=store, env={"INVOCATION_ID": "inv-0"}, now=_NOW)
    assert exc_wrong.value.code == "no_authority"

    # Attest job:oc-check-in: missing/blank INVOCATION_ID refuses missing_invocation_id with zero rows.
    _attest_unit(monkeypatch, tmp_path, "oc-check-in.service")
    for bad_env in ({}, {"INVOCATION_ID": "   "}):
        with pytest.raises(oc_standing.StandingError) as exc_inv:
            oc_standing.check_in(store=store, env=bad_env, now=_NOW)
        assert exc_inv.value.code == "missing_invocation_id"
    assert store.read("SELECT COUNT(*) AS c FROM messages")[0]["c"] == 0

    # First send creates one notice addressed to role:inbox with F6 X14 scheduled at:<T> wake.
    inv_id = "inv-abc123def456"
    first = oc_standing.check_in(store=store, env={"INVOCATION_ID": inv_id}, now=_NOW)
    assert first["created"] is True
    assert first["key"] == f"check-in:{inv_id}"
    assert first["to"] == "role:inbox"
    assert first["wake"].startswith("at:")
    msg = room.message_by_key(f"check-in:{inv_id}")["data"]
    assert msg["kind"] == "notice"
    assert msg["sender"] == "job:oc-check-in"
    assert "oc.sh view" in msg["body"]
    assert "oc.sh usage" in msg["body"]
    assert "call `context_status` with no arguments" in msg["body"]
    assert "oc.sh standing hand-over inbox --carry FILE" in msg["body"]

    # Repeat in the same invocation returns the existing row unchanged.
    second = oc_standing.check_in(store=store, env={"INVOCATION_ID": inv_id}, now=_NOW + 2.0)
    assert second["created"] is False
    assert second["id"] == first["id"]
    assert store.read("SELECT COUNT(*) AS c FROM messages WHERE key = ?", (f"check-in:{inv_id}",))[0]["c"] == 1

    # CLI exits 0 and prints JSON when asked.
    rc = oc_standing.main(["check-in", "--json"], store=store, env={"INVOCATION_ID": "inv-cli-2"}, now=_NOW + 5.0)
    assert rc == oc_standing.EXIT_OK

    # Allocator check-in refuses job:oc-check-in (wrong unit), succeeds as job:oc-allocator-check-in.
    with pytest.raises(oc_standing.StandingError) as exc_cross:
        oc_standing.check_in(role="allocator", store=store, env={"INVOCATION_ID": "inv-alloc-0"}, now=_NOW + 10.0)
    assert exc_cross.value.code == "no_authority"

    _attest_unit(monkeypatch, tmp_path, "oc-allocator-check-in.service")
    with pytest.raises(oc_standing.StandingError) as exc_cross_inb:
        oc_standing.check_in(role="inbox", store=store, env={"INVOCATION_ID": "inv-inb-cross"}, now=_NOW + 11.0)
    assert exc_cross_inb.value.code == "no_authority"

    alloc_inv = "inv-alloc-123456"
    alloc_first = oc_standing.check_in(role="allocator", store=store, env={"INVOCATION_ID": alloc_inv}, now=_NOW + 12.0)
    assert alloc_first["created"] is True
    assert alloc_first["key"] == f"allocator-check-in:{alloc_inv}"
    assert alloc_first["to"] == "role:allocator"
    alloc_msg = room.message_by_key(f"allocator-check-in:{alloc_inv}")["data"]
    assert alloc_msg["kind"] == "notice"
    assert alloc_msg["sender"] == "job:oc-allocator-check-in"
    assert "[ap:51IP7G]" in alloc_msg["body"]
    assert "call `context_status` with no arguments" in alloc_msg["body"]
    assert "oc.sh standing hand-over allocator --carry FILE" in alloc_msg["body"]

    # Idempotent repeat in the same invocation returns the same row.
    alloc_second = oc_standing.check_in(role="allocator", store=store, env={"INVOCATION_ID": alloc_inv}, now=_NOW + 14.0)
    assert alloc_second["created"] is False
    assert alloc_second["id"] == alloc_first["id"]

    # CLI check-in --role allocator --json exits 0.
    rc_alloc = oc_standing.main(
        ["check-in", "--role", "allocator", "--json"],
        store=store,
        env={"INVOCATION_ID": "inv-alloc-cli-2"},
        now=_NOW + 15.0,
    )
    assert rc_alloc == oc_standing.EXIT_OK


# ------------------------------------------------------------------ 11. holder single-role & all-4 listing


def test_holder_single_role_and_all_four_with_deadline_and_stand_down(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """holder reads Room.seat, Room.session, Room.deadline, and active stand-down; exit 5 for single unheld role."""
    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store, "mgr-p-1", number=421)
    _seed_session_row(store, "oc-inbox-5", engine="opencode", seat="role:inbox", seat_number=5, holds_seat=1)
    with store.write(("state", "supervision")) as tx:
        from engine.supervision.deadlines import Deadlines

        dl = Deadlines.issue(tx, "oc-inbox-5", _NOW - 10.0, "inbox start", ctx=_f5_ctx(), sender="mgr-p-1", now=_NOW - 100.0)
        tx.execute("UPDATE messages SET state = 'passed', passed_at = ? WHERE id = ?", (_NOW - 5.0, dl["deadline_id"]))

    # Stand down inbox so stood_down=True surfaces beside the act-stop fact (live_state='stopped').
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: None)
    oc_standing.stop("inbox", store=store, room=room, env=primary_env, now=_NOW, stop_engine_fn=lambda *a, **k: None)

    # Single held role -> exit 0, passed=True from recorded state, stood_down=True.
    rc_held = oc_standing.main(["holder", "inbox", "--json"], store=store, room=room, live=False)
    assert rc_held == oc_standing.EXIT_OK
    held_data = json.loads(capsys.readouterr().out)
    assert held_data["status"] == "held"
    assert held_data["holder"] == "oc-inbox-5"
    assert held_data["seat_number"] == 5
    assert held_data["stood_down"] is True
    assert held_data["deadline"]["passed"] is True

    # Single unheld role -> exit 5 (EXIT_UNHELD).
    rc_unheld = oc_standing.main(["holder", "desk"], store=store, room=room, live=False)
    assert rc_unheld == oc_standing.EXIT_UNHELD
    assert "unheld" in capsys.readouterr().out

    # All-4 listing -> exit 0 with all 4 keys.
    rc_all = oc_standing.main(["holder", "--json"], store=store, room=room, live=False)
    assert rc_all == oc_standing.EXIT_OK
    all_data = json.loads(capsys.readouterr().out)
    assert set(all_data.keys()) == {"primary", "inbox", "desk", "allocator"}
    assert all_data["primary"]["status"] == "held"
    assert all_data["desk"]["status"] == "no_holder"


# ------------------------------------------------------------------ 12. hand-over full matrix + Neon ban by Room engine


def test_hand_over_fresh_start_adopt_number_carry_dry_run_neon_ban_and_tx2_close(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """hand-over enforces --number first-bind-only, --carry file/stdin, --dry-run, Neon ban by Room engine (no prefix), and Tx 2 close."""
    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store)

    # Never-seated refuses number_required BEFORE spawn.
    with pytest.raises(oc_standing.StandingError) as exc_req:
        oc_standing.hand_over(
            "inbox",
            store=store,
            room=room,
            env=primary_env,
            catalog=_CATALOG,
            start_session_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start")),
        )
    assert exc_req.value.code == "number_required"

    # Neon background ban checked strictly via Room.session(S)["engine"], NOT any id prefix!
    _seed_session_row(store, "plain-session-no-prefix", engine="antigravity", role="worker")
    with pytest.raises(oc_standing.StandingError) as exc_neon:
        oc_standing.hand_over(
            "inbox",
            to="plain-session-no-prefix",
            number=1,
            store=store,
            room=room,
            env=primary_env,
            catalog=_CATALOG,
        )
    assert exc_neon.value.code == "neon_forbidden_for_background"

    # --dry-run writes nothing and spawns nothing.
    dry = oc_standing.hand_over(
        "inbox",
        number=10,
        dry_run=True,
        store=store,
        room=room,
        env=primary_env,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
        start_session_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("dry-run must not start")),
    )
    assert dry["dry_run"] is True
    assert dry["seat_number"] == 10
    assert dry["engine"] == "opencode"
    assert room.seat("role:inbox")["data"]["status"] == "no_holder"

    # Fresh start with --carry file seats #10 and writes carry under 'From your predecessor'.
    carry_file = tmp_path / "carry.md"
    carry_file.write_text("Two items pending in inbox.", encoding="utf-8")
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "oc-inbox-10"})
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda _sid: (200, {}))

    started = oc_standing.hand_over(
        "inbox",
        number=10,
        carry_file=str(carry_file),
        store=store,
        room=room,
        env=primary_env,
        now=_NOW,
        catalog=_CATALOG,
        choose_seat_fn=_opencode_choice,
    )
    assert started["mode"] == "start"
    assert started["session"] == "oc-inbox-10"
    assert started["seat_number"] == 10
    msg10 = room.message_by_key("bind:role:inbox:10")["data"]
    assert "## From your predecessor" in msg10["body"]
    assert "Two items pending in inbox." in msg10["body"]

    # Subsequent bind refuses --number before spawn.
    with pytest.raises(oc_standing.StandingError) as exc_ref:
        oc_standing.hand_over(
            "inbox",
            number=99,
            store=store,
            room=room,
            env=primary_env,
            catalog=_CATALOG,
            start_session_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start")),
        )
    assert exc_ref.value.code == "number_refused"

    # --carry '-' reads stdin.
    monkeypatch.setattr("sys.stdin", io.StringIO("Stdin carry text."))
    _seed_session_row(store, "oc-inbox-11", engine="opencode")
    adopted = oc_standing.hand_over(
        "inbox",
        to="oc-inbox-11",
        carry_file="-",
        store=store,
        room=room,
        env=primary_env,
        now=_NOW + 5.0,
        catalog=_CATALOG,
    )
    assert adopted["seat_number"] == 11
    assert "Stdin carry text." in room.message_by_key("bind:role:inbox:11")["data"]["body"]
    # Hand-over stopped the outgoing #10 holder atomically.
    out10 = room.session("oc-inbox-10", live=False)["data"]
    assert out10["live_state"] == "stopped"
    assert out10["ended_by_act"] is True

    # Refusal in Tx 2 after Tx 1 start stops S_new via stop_session before raising.
    closed_sids: list[str] = []

    def _start_and_race(**kwargs: Any) -> str:
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **_kw: {"id": "oc-inbox-race"})
        sid = oc_seat._start_engine_session(**kwargs)
        # Swap holder before Tx 2 so Tx 2 raises holder_changed.
        _seed_session_row(store, "oc-inbox-12", engine="opencode", seat="role:inbox", seat_number=12, holds_seat=0)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'oc-inbox-11'")
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'oc-inbox-12'")
        return sid

    orig_close = oc_seat.stop_session

    def _spy_close(sid: str, **kw: Any) -> dict[str, Any]:
        closed_sids.append(sid)
        return orig_close(sid, **kw)

    with pytest.raises(oc_standing.StandingError) as exc_race:
        oc_standing.hand_over(
            "inbox",
            store=store,
            room=room,
            env=primary_env,
            now=_NOW + 10.0,
            catalog=_CATALOG,
            choose_seat_fn=_opencode_choice,
            start_session_fn=_start_and_race,
            close_session_fn=_spy_close,
        )
    assert exc_race.value.code == "holder_changed"
    assert closed_sids == ["oc-inbox-race"]
    race_sess = room.session("oc-inbox-race", live=False)["data"]
    assert race_sess["live_state"] == "stopped"
    assert race_sess["ended_by_act"] is True
    # Lifecycle [ap:40QKKD] rev 5 §5.5: a failed Tx 2's rolled-back start owes nothing, so X22 retires its deadline.
    race_dl = room.deadline("oc-inbox-race")["data"]["message"]
    assert (race_dl["state"], race_dl["returned_why"]) == ("returned", "retired")


# ------------------------------------------------------------------ 13. config/standing_roles.toml & zero env override


def test_standing_roles_toml_schema_and_no_env_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """config/standing_roles.toml has exact 4 roles, valid stamp/background rows, zero retired keys, and ignores OC_STANDING_ROLES."""
    bogus = tmp_path / "bogus.toml"
    bogus.write_text("invalid = [toml", encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(bogus))

    roles = oc_standing.load_standing_roles()
    assert tuple(roles.keys()) == ("primary", "inbox", "desk", "allocator")
    assert roles["primary"].recoverable is False
    for r in ("inbox", "desk", "allocator"):
        assert roles[r].recoverable is True
        assert roles[r].template
        assert roles[r].ladder

    bw_rows = allocator_providers.background_work()["rows"]
    for name, cfg in roles.items():
        assert cfg.row in bw_rows, f"{name}.row={cfg.row!r} missing from allocator-providers background_work.rows"
        assert cfg.instructions

    raw = tomllib.loads((CONFIG_DIR / "standing_roles.toml").read_text(encoding="utf-8"))
    assert set(raw.keys()) == {"role"}
    assert "watch" not in raw["role"]
    for entry in raw["role"].values():
        assert not ({"adopt", "elect", "duties", "grace", "target", "agent"} & set(entry.keys()))

    # Explicit invalid path fails closed.
    bad = tmp_path / "bad_roles.toml"
    bad.write_text("[role.inbox]\ntitle = 'Inbox'\n", encoding="utf-8")
    with pytest.raises(oc_standing.StandingError) as exc_bad:
        oc_standing.load_standing_roles(bad)
    assert exc_bad.value.code == "invalid_standing_roles"


# ------------------------------------------------------------------ 14. manager_session_ids syntax-only


def test_manager_session_ids_syntax_only_pruned() -> None:
    """import_historical_title is deleted, historical_import is False, and surviving syntax helpers stay intact."""
    assert not hasattr(msid, "import_historical_title")
    desc = msid.grammar_descriptor()
    assert desc["historical_import"] is False
    assert desc["schema_version"] == 1

    parsed = msid.parse_manager_session("Manager-Session-421-b")
    assert parsed == msid.ManagerSessionId(421, "b")
    assert msid.format_manager_session(parsed) == "Manager-Session-421-b"
    assert msid.format_short_stamp(parsed) == "421-b"
    assert msid.parse_manager_session("84.B", allow_bare=True) == msid.ManagerSessionId(84, "b")
    assert msid.extract_from_dock_name("[ap:ABC123] Manager-Session-420 · topic") == msid.ManagerSessionId(420)
    assert msid.find_manager_sessions("See Manager-Session-408 and Manager-Session-417-a.") == (
        "Manager-Session-408",
        "Manager-Session-417-a",
    )


# ------------------------------------------------------------------ 15. Systemd unit templates & field_ownership.toml


def test_systemd_unit_templates_and_field_ownership_rows() -> None:
    """All three standing unit pairs (recover, inbox check-in, allocator check-in) and field_ownership.toml rows match the locked contract."""
    recover_svc = (SYSTEMD_DIR / "oc-standing-recover.service").read_text(encoding="utf-8")
    recover_tmr = (SYSTEMD_DIR / "oc-standing-recover.timer").read_text(encoding="utf-8")
    checkin_svc = (SYSTEMD_DIR / "oc-check-in.service").read_text(encoding="utf-8")
    checkin_tmr = (SYSTEMD_DIR / "oc-check-in.timer").read_text(encoding="utf-8")
    alloc_ci_svc = (SYSTEMD_DIR / "oc-allocator-check-in.service").read_text(encoding="utf-8")
    alloc_ci_tmr = (SYSTEMD_DIR / "oc-allocator-check-in.timer").read_text(encoding="utf-8")

    for text, cmd in (
        (recover_svc, 'ExecStart=/bin/bash "@OC_SH@" standing recover'),
        (checkin_svc, 'ExecStart=/bin/bash "@OC_SH@" standing check-in'),
        (alloc_ci_svc, 'ExecStart=/bin/bash "@OC_SH@" standing check-in --role allocator'),
    ):
        assert "Type=oneshot" in text
        assert cmd in text
        assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in text
        assert "ConditionPathExists=!/var/lib/oc-tripwire/halt.lock" in text
        assert "TimeoutStartSec=3600" in text
        assert "TimeoutStopSec=3600" in text
        assert "infinity" not in text.lower()
        assert "[ap:ERSQ0A]" in text
        assert "D-460" in text and "D-481" in text and "D-504" in text
        assert "measured 2026-12-" in text

    assert "OnBootSec=5min" in recover_tmr
    assert "OnUnitActiveSec=5min" in recover_tmr
    assert "Persistent=false" in recover_tmr
    assert "WantedBy=timers.target" in recover_tmr

    for tmr in (checkin_tmr, alloc_ci_tmr):
        assert "OnBootSec=50min" in tmr
        assert "OnUnitActiveSec=50min" in tmr
        assert "Persistent=false" in tmr
        assert "WantedBy=timers.target" in tmr

    fo = tomllib.loads((CONFIG_DIR / "field_ownership.toml").read_text(encoding="utf-8"))
    actors = {row["id"]: row for row in fo["non_session_actors"]}
    assert actors["job:oc-standing-recover"]["unit"] == "oc-standing-recover.service"
    assert set(actors["job:oc-standing-recover"]["acts"]) == {"own_failure", "notice", "standing_recover", "close"}
    assert actors["job:oc-check-in"]["unit"] == "oc-check-in.service"
    assert set(actors["job:oc-check-in"]["acts"]) == {"own_failure", "notice"}
    assert actors["job:oc-allocator-check-in"]["unit"] == "oc-allocator-check-in.service"
    assert set(actors["job:oc-allocator-check-in"]["acts"]) == {"own_failure", "notice"}

    units = {row["unit"]: row for row in fo["units"]}
    for svc_name, tmr_name in (
        ("oc-standing-recover.service", "oc-standing-recover.timer"),
        ("oc-check-in.service", "oc-check-in.timer"),
        ("oc-allocator-check-in.service", "oc-allocator-check-in.timer"),
    ):
        row = units[svc_name]
        assert row["owner_unit"] == "unit8"
        assert row["manager"] == "system"
        assert row["class"] == "timer_job"
        assert row["timer"] == tmr_name
        assert row["halt_class"] == "pause"


# ------------------------------------------------------------------ 16. Room.seat_latest_number & covering index EQP


def test_room_seat_latest_number_functional_and_covering_index_plan() -> None:
    """Room.seat_latest_number ignores crashed seat_number=NULL starts, returns max seat_number, and uses covering index with zero scan."""
    store = _make_store()
    room = Room(store)

    # Empty -> None.
    ans0 = room.seat_latest_number("role:inbox")
    assert ans0["ok"] is True
    assert ans0["data"] == {"seat": "role:inbox", "seat_number": None}

    # Crashed start (seat_number IS NULL) -> still None.
    _seed_session_row(store, "oc-crashed", engine="opencode", seat="role:inbox", seat_number=None, holds_seat=0)
    assert room.seat_latest_number("role:inbox")["data"]["seat_number"] is None

    # Multiple seatings -> returns max seat_number.
    _seed_session_row(store, "oc-i-2", engine="opencode", seat="role:inbox", seat_number=2, holds_seat=0)
    _seed_session_row(store, "oc-i-9", engine="opencode", seat="role:inbox", seat_number=9, holds_seat=1)
    _seed_session_row(store, "oc-i-5", engine="opencode", seat="role:inbox", seat_number=5, holds_seat=0)
    _seed_session_row(store, "oc-d-99", engine="opencode", seat="role:desk", seat_number=99, holds_seat=1)
    assert room.seat_latest_number("role:inbox")["data"]["seat_number"] == 9
    assert room.seat_latest_number("role:desk")["data"]["seat_number"] == 99

    # Un-hinted EXPLAIN QUERY PLAN proves covering index with zero SCAN and zero TEMP B-TREE.
    plan = store.read(
        "EXPLAIN QUERY PLAN SELECT seat_number FROM sessions "
        "WHERE seat = ? AND seat IS NOT NULL AND seat_number IS NOT NULL "
        "ORDER BY seat_number DESC LIMIT 1",
        ("role:inbox",),
    )
    details = " | ".join(str(r["detail"]) for r in plan)
    assert "USING COVERING INDEX idx_sessions_seat_seat_number" in details
    assert "SCAN" not in details
    assert "TEMP B-TREE" not in details


# ------------------------------------------------------------------ 17. declarative Desk standing seats admit Neon


def test_declarative_desk_on_neon_standing_hand_over_adopt_and_recover(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """role:desk uses row=MGR_TOOL.desk and admits Neon declaratively; inbox & allocator stay refused."""
    roles = oc_standing.load_standing_roles()
    assert roles["desk"].row == "MGR_TOOL.desk"
    assert roles["inbox"].row == "MGR_TOOL.inbox"
    assert roles["allocator"].row == "MGR_TOOL.allocator"

    store = _make_store()
    room = Room(store)
    primary_env = _seed_primary(store)
    _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")

    seen_neon_allowed: list[tuple[str | None, bool]] = []

    def _neon_choice(role_arg: Any, *_args: Any, **kwargs: Any) -> SeatChoice:
        seen_neon_allowed.append((kwargs.get("ladder"), bool(kwargs.get("neon_allowed"))))
        return SeatChoice(
            agent="quick-neon-xhigh",
            model="antigravity/gemini-4-neon",
            variant="xhigh",
            pool="neon",
            pool_read=None,
            passed_over=(),
            ladder=kwargs.get("ladder") or "desk_dispatcher",
            rung="r1",
        )

    started_sids = iter(["agy-desk-start-1", "agy-desk-recover-3"])
    started_rows: list[tuple[str, str | None, str]] = []

    def _fake_start(**kwargs: Any) -> str:
        sid = next(started_sids)
        started_rows.append((sid, kwargs.get("row"), str(kwargs.get("engine"))))
        _seed_session_row(
            store,
            sid,
            engine=str(kwargs["engine"]),
            role=str(kwargs.get("role") or "standing"),
            seat=kwargs.get("seat"),
            seat_number=None,
            holds_seat=0,
            pid=3001,
            pid_start=30010,
            started_by_job="job:oc-standing-recover" if kwargs.get("attested_job_start") else None,
        )
        return sid

    # 1. hand-over fresh start on desk passes neon_allowed=True and admits Neon on row MGR_TOOL.desk.
    ho_start = oc_standing.hand_over(
        "desk",
        number=1,
        store=store,
        room=room,
        env=primary_env,
        now=_NOW,
        catalog=_CATALOG,
        choose_seat_fn=_neon_choice,
        start_session_fn=_fake_start,
    )
    assert ho_start["mode"] == "start"
    assert ho_start["engine"] == "antigravity"
    assert ho_start["session"] == "agy-desk-start-1"
    assert ho_start["seat_number"] == 1
    assert seen_neon_allowed[-1] == ("desk_dispatcher", True)
    assert started_rows[-1] == ("agy-desk-start-1", "MGR_TOOL.desk", "antigravity")

    # 2. hand-over --to <neon_sid> on desk admits Neon adoption cleanly and closes outgoing desk holder.
    stopped_desk: list[tuple[str, str, int | None]] = []
    _seed_session_row(store, "agy-desk-adopt-2", engine="antigravity", role="standing", pid=3002, pid_start=30020)
    ho_adopt = oc_standing.hand_over(
        "desk",
        to="agy-desk-adopt-2",
        store=store,
        room=room,
        env=primary_env,
        now=_NOW + 5.0,
        catalog=_CATALOG,
        stop_engine_fn=lambda eng, sid, gen, **_kw: stopped_desk.append((eng, sid, gen)),
    )
    assert ho_adopt["mode"] == "adopt"
    assert ho_adopt["engine"] == "antigravity"
    assert ho_adopt["session"] == "agy-desk-adopt-2"
    assert ho_adopt["seat_number"] == 2
    desk_out = room.session("agy-desk-start-1", live=False)["data"]
    assert desk_out["live_state"] == "stopped"
    assert desk_out["ended_by_act"] is True
    assert stopped_desk == [("antigravity", "agy-desk-start-1", 1)]

    # 3. recover(role="desk") passes neon_allowed=True, recovers desk on Neon cleanly,
    # leaves process_gone predecessor open (N-7) and retires its waiting deadline via X2 ('retired').
    _patch_process(monkeypatch, {3002: "gone"})
    assert room.deadline("agy-desk-adopt-2")["data"]["message"]["state"] == "waiting"
    rec_desk = oc_standing.recover(
        role="desk",
        store=store,
        room=room,
        env={},
        now=_NOW + 10.0,
        catalog=_CATALOG,
        choose_seat_fn=_neon_choice,
        start_session_fn=_fake_start,
    )
    assert rec_desk["failed"] is False
    assert rec_desk["outcomes"][0]["status"] == "recovered"
    assert rec_desk["outcomes"][0]["session"] == "agy-desk-recover-3"
    assert rec_desk["outcomes"][0]["seat_number"] == 3
    desk_prev = room.session("agy-desk-adopt-2", live=False)["data"]
    assert desk_prev["live_state"] == "running"
    assert desk_prev["ended_by_act"] is False
    assert room.deadline("agy-desk-adopt-2")["data"]["message"]["state"] == "returned"
    assert room.deadline("agy-desk-adopt-2")["data"]["message"]["returned_why"] == "retired"
    assert seen_neon_allowed[-1] == ("desk_dispatcher", True)
    assert started_rows[-1] == ("agy-desk-recover-3", "MGR_TOOL.desk", "antigravity")

    # 4. inbox and allocator pass neon_allowed=False and refuse Neon across fresh start, --to adopt, and recover.
    _seed_session_row(store, "agy-bg-refused", engine="antigravity", role="worker")
    for bg_role, bg_ladder in (("inbox", "inbox_agent"), ("allocator", "allocator_agent")):
        with pytest.raises(oc_standing.StandingError) as exc_start:
            oc_standing.hand_over(
                bg_role,
                number=1,
                store=store,
                room=room,
                env=primary_env,
                now=_NOW + 15.0,
                catalog=_CATALOG,
                choose_seat_fn=_neon_choice,
                start_session_fn=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not start Neon")),
            )
        assert exc_start.value.code == "neon_forbidden_for_background"
        assert seen_neon_allowed[-1] == (bg_ladder, False)

        with pytest.raises(oc_standing.StandingError) as exc_adopt:
            oc_standing.hand_over(
                bg_role,
                to="agy-bg-refused",
                number=1,
                store=store,
                room=room,
                env=primary_env,
                now=_NOW + 16.0,
                catalog=_CATALOG,
            )
        assert exc_adopt.value.code == "neon_forbidden_for_background"

        _seed_session_row(
            store,
            f"oc-{bg_role}-prev",
            engine="opencode",
            seat=f"role:{bg_role}",
            seat_number=1,
            holds_seat=0,
            live_state="stopped",
        )
        rec_bg = oc_standing.recover(
            role=bg_role,
            store=store,
            room=room,
            env={},
            now=_NOW + 20.0,
            catalog=_CATALOG,
            choose_seat_fn=_neon_choice,
            start_session_fn=lambda **_kw: (_ for _ in ()).throw(AssertionError("must not recover Neon")),
        )
        assert rec_bg["failed"] is True
        assert rec_bg["outcomes"][0]["status"] == "refused"
        assert rec_bg["outcomes"][0]["code"] == "neon_forbidden_for_background"
        assert seen_neon_allowed[-1] == (bg_ladder, False)


# ------------------------------------------------------------------ 18. A23 planned-wait launch instructions (§3.7)


def test_standing_launch_instructions_pair_planned_wait_with_explicit_checkin() -> None:
    """Composed standing inputs carry context and handover duties, preserving deadlines, timers, primary and launch metadata."""
    roles = oc_standing.load_standing_roles()

    inbox_instr = roles["inbox"].instructions
    assert "Start every pass with `oc.sh checkin` before any work." in inbox_instr
    assert "job:oc-check-in" in inbox_instr
    assert "Never arm a private timer" in inbox_instr
    assert "when no input remains owed, your deadline clears until the next arrival." in inbox_instr

    alloc_instr = roles["allocator"].instructions
    assert "Start every pass with `oc.sh checkin` before any work." in alloc_instr
    assert "job:oc-allocator-check-in" in alloc_instr
    assert "Never arm a private check-in timer" in alloc_instr
    assert "ring --at +50m" not in alloc_instr
    assert "when no input remains owed, your deadline clears until the next arrival." in alloc_instr

    desk_instr = roles["desk"].instructions
    assert "Start every pass with `oc.sh checkin` before any work." in desk_instr
    assert "oc.sh checkin --until T" in desk_instr
    assert "when no input remains owed, your stop clears the deadline until the next arrival." in desk_instr

    for role in ("inbox", "desk", "allocator"):
        first_input = oc_standing._compose_seat_instructions(
            roles[role], seat_number=1, predecessor=None, carry=None,
        )
        assert "call `context_status` with no arguments" in first_input
        assert "between batches during a long pass" in first_input
        assert f"oc.sh standing hand-over {role} --carry FILE" in first_input

    # role.primary remains unchanged (no oc.sh checkin) and every non-instruction scalar is preserved.
    assert "oc.sh checkin" not in roles["primary"].instructions
    assert roles["primary"].title == "Manager"
    assert roles["primary"].dock == "adee3c89"
    assert roles["primary"].template == ""
    assert roles["primary"].ladder == ""
    assert roles["primary"].row == "MANAGER"
    assert roles["primary"].recoverable is False
    assert (roles["inbox"].title, roles["inbox"].dock, roles["inbox"].template, roles["inbox"].ladder, roles["inbox"].row, roles["inbox"].recoverable, roles["inbox"].context_target) == (
        "Inbox", "5d596123", "[ap:MUYUJ9]", "inbox_agent", "MGR_TOOL.inbox", True, 0.30
    )
    assert (roles["desk"].title, roles["desk"].dock, roles["desk"].template, roles["desk"].ladder, roles["desk"].row, roles["desk"].recoverable, roles["desk"].context_target) == (
        "Desk", "[ap:S1GYXQ]", "[ap:DGIFE2]", "desk_dispatcher", "MGR_TOOL.desk", True, None
    )
    assert (roles["allocator"].title, roles["allocator"].dock, roles["allocator"].template, roles["allocator"].ladder, roles["allocator"].row, roles["allocator"].recoverable, roles["allocator"].context_target) == (
        "Allocator", "[ap:5HJ140]", "[ap:S9M5VD]", "allocator_agent", "MGR_TOOL.allocator", True, None
    )


def test_standing_hand_over_and_recover_pass_prefer_quick_and_shared_location(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """DD-02: oc_standing hand_over and recover select prefer_quick=True and forward shared prepared inputs."""
    import prompt_composer

    store = _make_store()
    try:
        room = Room(store)
        primary_env = _seed_primary(store)
        _attest_unit(monkeypatch, tmp_path, "oc-standing-recover.service")

        choose_calls: list[dict[str, Any]] = []
        start_calls: list[dict[str, Any]] = []
        started_sids = iter(["ses_inbox_dd02_1", "ses_inbox_dd02_2"])

        def _opencode_choice(*_args: Any, **kwargs: Any) -> SeatChoice:
            choose_calls.append(dict(kwargs))
            return SeatChoice(
                agent="quick-sol61-high",
                model="openai/gpt-6-sol",
                variant="high",
                pool=None,
                pool_read=None,
                passed_over=(),
                ladder=kwargs.get("ladder") or "inbox_agent",
                rung="r1",
            )

        def _fake_start(**kwargs: Any) -> str:
            sid = next(started_sids)
            start_calls.append(dict(kwargs))
            _seed_session_row(
                store,
                sid,
                engine=str(kwargs["engine"]),
                role=str(kwargs.get("role") or "standing"),
                seat=kwargs.get("seat"),
                seat_number=None,
                holds_seat=0,
                started_by_job="job:oc-standing-recover" if kwargs.get("attested_job_start") else None,
            )
            return sid

        expected = oc_seat.prepare_launch_inputs(
            "opencode", mode="quick", agent="quick-sol61-high", model="openai/gpt-6-sol", variant="high",
        )
        expected_prompt = prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"]

        ho = oc_standing.hand_over(
            "inbox",
            number=1,
            store=store,
            room=room,
            env=primary_env,
            now=_NOW,
            catalog=_CATALOG,
            choose_seat_fn=_opencode_choice,
            start_session_fn=_fake_start,
        )
        assert ho["mode"] == "start" and ho["session"] == "ses_inbox_dd02_1"
        assert choose_calls[-1]["prefer_quick"] is True
        assert start_calls[-1]["cwd"] == expected["cwd"] == str(oc_seat.QUICK_DIR)
        assert start_calls[-1]["system_prompt"] == expected["system_prompt"] == expected_prompt
        assert start_calls[-1]["variant"] == expected["variant"] == "high"
        assert start_calls[-1]["requested_model"] == expected["requested_model"]

        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0, live_state = 'stopped' WHERE id = 'ses_inbox_dd02_1'")

        rec = oc_standing.recover(
            role="inbox",
            store=store,
            room=room,
            env={},
            now=_NOW + 10.0,
            catalog=_CATALOG,
            choose_seat_fn=_opencode_choice,
            start_session_fn=_fake_start,
        )
        assert rec["failed"] is False
        assert rec["outcomes"][0]["status"] == "recovered"
        assert rec["outcomes"][0]["session"] == "ses_inbox_dd02_2"
        assert choose_calls[-1]["prefer_quick"] is True
        assert start_calls[-1]["cwd"] == expected["cwd"] == str(oc_seat.QUICK_DIR)
        assert start_calls[-1]["system_prompt"] == expected["system_prompt"] == expected_prompt
        assert start_calls[-1]["variant"] == expected["variant"] == "high"
        assert start_calls[-1]["requested_model"] == expected["requested_model"]
    finally:
        store.close()

