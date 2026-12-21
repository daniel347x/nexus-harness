"""Real-boundary regression tests for `oc.sh room session-meta set` ([ap:ZWC7ER], [ap:P653SR] rev 2)."""
from __future__ import annotations

from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

import history_trim
import oc_history
import oc_history_settings
import oc_optimizer as O
import oc_room
import oc_seat_posture
from engine.alloc.schema import ensure as ensure_alloc
from engine.app.schema import ensure as ensure_app
from engine.desk.schema import ensure as ensure_desk
from engine.login.schema import ensure as ensure_login
from engine.mark.schema import ensure as ensure_mark
from engine.neon_gate.schema import ensure as ensure_neon_gate
from engine.operations.schema import ensure as ensure_operations
from engine.optimizer.schema import ensure as ensure_optimizer
from engine.purge.schema import ensure as ensure_purge
from engine.room import Room
from engine.state import programs as state_programs, seal_write_modules, sessions as state_sessions
from engine.state.schema import ensure as ensure_state
from engine.store import Store
from engine.supervision.schema import ensure as ensure_supervision

NOW = 1_800_000_000.0
PRIMARY_SID = "cc-00000000-0000-0000-0000-000000000442"
PRIMARY_TOK = "primary-binding-token-442"
AGY_SID = "agy-00000000-0000-0000-0000-000000000777"
AGY_TOK = "agy-binding-token-777"


def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _read_session(db_path: Path, sid: str) -> dict[str, Any]:
    room = Room.open(db_path)
    try:
        return room.session(sid, live=False)
    finally:
        room.store.close()


def _seed_session(tx: Any, sid: str, **cols: Any) -> None:
    values = {
        "id": sid,
        "engine": "opencode",
        "role": "worker",
        "model": "openai/gpt-6.1",
        "generation": 1,
        "boot_id": "boot-1",
        "binding_sha256": None,
        "program": None,
        "seat": None,
        "seat_number": None,
        "holds_seat": 0,
        "covered_seq": 0,
        "program_kind": "freestanding",
        "close_on_done": 0,
        "socket": None,
        "live_state": "running",  # Lifecycle §2.2: seed the recorded running fact.
        "started_at": NOW - 600.0,
        **cols,
    }
    tx.execute(
        f"INSERT INTO sessions ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        tuple(values.values()),
    )


def _make_store(tmp_path: Path, name: str = "session-meta.sqlite3") -> Path:
    db_path = tmp_path / name
    with Store.open(db_path, create=True) as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        ensure_purge(st)
        ensure_supervision(st)
        ensure_operations(st)
        ensure_login(st)
        ensure_neon_gate(st)
        with st.write("alloc") as tx:
            tx.execute(
                """INSERT INTO alloc_ladders
                   (ladder_id, scope_kind, scope_key, ladder_name, roles_json, enabled, pinned, version, updated_at, updated_by)
                   VALUES
                   ('global:*:wallclock_optimizers', 'global', '*', 'wallclock_optimizers', '["wallclock_optimizers"]', 1, 0, 1, 100.0, 'test')"""
            )
            tx.execute(
                """INSERT INTO alloc_ladder_rungs
                   (ladder_id, tier, ordinal, agent, model, effort, account, route_pool, banned)
                   VALUES
                   ('global:*:wallclock_optimizers', 'preferred', 0, 'quick-sol61-xhigh', 'openai/gpt-6.1', 'xhigh', '', 'chatgpt', 0)"""
            )
        with st.write("state") as tx:
            tx.execute(
                """INSERT INTO programs (id, kind, title, lifecycle, notes_ap, excluded_families, started_at, started_by)
                   VALUES ('[ap:PRG001]', 'full', '[ap:PRG001] PROGRAM · One', 'open', '[ap:NOT001]', '[]', 100.0, 'engine'),
                          ('[ap:PRG002]', 'quick', '[ap:PRG002] ⚡ QUICK PROGRAM · Two', 'open', '[ap:NOT002]', '[]', 100.0, 'engine')"""
            )
            _seed_session(
                tx,
                PRIMARY_SID,
                engine="claude",
                role="manager",
                model="anthropic/claude-opus-5-5",
                generation=1,
                binding_sha256=_sha256(PRIMARY_TOK),
                seat="role:primary",
                seat_number=442,
                holds_seat=1,
                socket=None,
            )
            _seed_session(
                tx,
                AGY_SID,
                engine="antigravity",
                role="worker",
                model="antigravity/gemini-4-neon",
                generation=2,
                binding_sha256=_sha256(AGY_TOK),
                program="[ap:PRG001]",
                program_kind="program",
                socket=None,
            )
            _seed_session(tx, "ses_other", role="worker", program="[ap:PRG001]", program_kind="program", socket=None)
            _seed_session(tx, "ses_non_primary", role="worker", program="[ap:PRG001]", program_kind="program", socket=None)
            _seed_session(
                tx,
                "ses_closed",
                role="worker",
                program="[ap:PRG001]",
                program_kind="program",
                live_state="stopped",
                socket=None,
            )
    return db_path


def _primary_env() -> dict[str, str]:
    return {
        "CC_CONTEXT_EXECUTION_ID": PRIMARY_SID,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": PRIMARY_TOK,
    }


def _agy_env(*, generation: str = "2", binding: str = AGY_TOK) -> dict[str, str]:
    return {
        "AGY_CONTEXT_EXECUTION_ID": AGY_SID,
        "AGY_CONTEXT_GENERATION": generation,
        "AGY_CONTEXT_BINDING": binding,
    }


def _stub_choose_seat(monkeypatch: pytest.MonkeyPatch) -> None:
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


def _catalog() -> dict[str, Any]:
    return {
        "models": {
            "openai/gpt-6.1": {"family": "chatgpt"},
            "anthropic/claude-opus-5-5": {"family": "claude"},
            "antigravity/gemini-4-neon": {"family": "neon"},
        },
        "ladders": {},
        "rules": {},
    }


def test_primary_socket_declare_unblocks_optimizer_once_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Real-boundary end-to-end: null primary socket refuses once-over; session-meta set declares it and unblocks dry-run."""
    db_path = _make_store(tmp_path)
    _stub_choose_seat(monkeypatch)

    with Store.open(db_path, create=False) as store:
        rc_before = O.cmd_once_over(store=store, dry_run=True, now=NOW, catalog=_catalog())
    out_before = capsys.readouterr().out
    assert rc_before != 0
    assert "primary_socket_not_recorded" in out_before

    rc_set = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:rfne1v]", "--db", str(db_path), "--json"],
        env=_primary_env(),
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc_set == 0, payload
    assert payload["ok"] is True
    assert payload["data"] == {"id": PRIMARY_SID, "socket": "[ap:RFNE1V]", "declared": True}

    sess = _read_session(db_path, PRIMARY_SID)
    assert sess["ok"] is True
    assert sess["data"]["socket"] == "[ap:RFNE1V]"

    with Store.open(db_path, create=False) as store:
        rc_after = O.cmd_once_over(store=store, dry_run=True, now=NOW, catalog=_catalog())
    out_after = capsys.readouterr().out
    assert rc_after == 0
    assert "beneath [ap:RFNE1V]" in out_after


def test_optimizer_refusal_hints_session_meta_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Optimizer refusal for null primary socket points directly to `oc.sh room session-meta set`."""
    db_path = _make_store(tmp_path)
    with Store.open(db_path, create=False) as store:
        rc = O.cmd_once_over(store=store, dry_run=True, now=NOW, catalog=_catalog())
    out = capsys.readouterr().out
    assert rc != 0
    assert "primary_socket_not_recorded" in out
    assert f"oc.sh room session-meta set {PRIMARY_SID} --socket [ap:X]" in out


def test_session_meta_set_idempotent_and_conflict(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Same-AP retry is idempotent (exit 0, declared=False); different-AP refuses conflict (exit 5) without overwrite."""
    db_path = _make_store(tmp_path)
    env = _primary_env()

    rc1 = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:RFNE1V]", "--db", str(db_path), "--json"],
        env=env,
    )
    p1 = json.loads(capsys.readouterr().out)
    assert rc1 == 0, p1
    assert p1["ok"] is True and p1["data"] == {"id": PRIMARY_SID, "socket": "[ap:RFNE1V]", "declared": True}

    # Identical retry (exact uppercase and lowercase input) succeeds honestly with declared=False.
    for raw in ("[ap:RFNE1V]", "[ap:rfne1v]"):
        rc_same = oc_room.main(
            ["session-meta", "set", PRIMARY_SID, "--socket", raw, "--db", str(db_path), "--json"],
            env=env,
        )
        p_same = json.loads(capsys.readouterr().out)
        assert rc_same == 0
        assert p_same["ok"] is True
        assert p_same["data"] == {"id": PRIMARY_SID, "socket": "[ap:RFNE1V]", "declared": False}

    # Different AP refuses conflict (exit 5) with stored + requested details and zero overwrite.
    rc_diff = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:OTHER1]", "--db", str(db_path), "--json"],
        env=env,
    )
    p_diff = json.loads(capsys.readouterr().out)
    assert rc_diff == 5
    assert p_diff["ok"] is False
    assert p_diff["error"]["code"] == "conflict"
    assert p_diff["data"] == {
        "id": PRIMARY_SID,
        "socket": "[ap:RFNE1V]",
        "requested_socket": "[ap:OTHER1]",
    }

    assert _read_session(db_path, PRIMARY_SID)["data"]["socket"] == "[ap:RFNE1V]"


def test_session_meta_set_authority_and_attestation_matrix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Enforces I-3 caller attestation and self-or-role:primary authority through sessions.declare_socket."""
    db_path = _make_store(tmp_path)

    # role:primary declares socket on another open session -> exit 0.
    rc_prim_other = oc_room.main(
        ["session-meta", "set", "ses_other", "--socket", "[ap:SUB001]", "--db", str(db_path), "--json"],
        env=_primary_env(),
    )
    p_prim_other = json.loads(capsys.readouterr().out)
    assert rc_prim_other == 0, p_prim_other
    assert p_prim_other["ok"] is True
    assert p_prim_other["data"] == {"id": "ses_other", "socket": "[ap:SUB001]", "declared": True}

    # Non-primary attempts to declare socket on another session -> exit 3, no_authority, row stays NULL.
    rc_noauth = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:BAD001]", "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_non_primary"},
    )
    p_noauth = json.loads(capsys.readouterr().out)
    assert rc_noauth == 3 and p_noauth["ok"] is False and p_noauth["error"]["code"] == "no_authority"
    assert _read_session(db_path, PRIMARY_SID)["data"]["socket"] is None

    # Non-primary declares its own socket -> exit 0.
    rc_self = oc_room.main(
        ["session-meta", "set", "ses_non_primary", "--socket", "[ap:SLF001]", "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_non_primary"},
    )
    p_self = json.loads(capsys.readouterr().out)
    assert rc_self == 0 and p_self["data"] == {"id": "ses_non_primary", "socket": "[ap:SLF001]", "declared": True}

    # Unattested env -> exit 3, no_identity.
    rc_noid = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:RFNE1V]", "--db", str(db_path), "--json"],
        env={},
    )
    assert rc_noid == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_identity"

    # Two session env vars -> exit 3, several_identities.
    rc_multi = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:RFNE1V]", "--db", str(db_path), "--json"],
        env={**_primary_env(), "OPENCODE_SESSION_ID": "ses_non_primary"},
    )
    assert rc_multi == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "several_identities"

    # Claude stale generation & wrong binding -> exit 3.
    rc_cc_gen = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:RFNE1V]", "--db", str(db_path), "--json"],
        env={**_primary_env(), "CC_CONTEXT_GENERATION": "9"},
    )
    assert rc_cc_gen == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "stale_generation"

    rc_cc_bind = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:RFNE1V]", "--db", str(db_path), "--json"],
        env={**_primary_env(), "CC_CONTEXT_BINDING": "wrong-token"},
    )
    assert rc_cc_bind == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "binding_mismatch"

    # Antigravity stale generation & wrong binding -> exit 3; valid -> exit 0.
    rc_agy_gen = oc_room.main(
        ["session-meta", "set", AGY_SID, "--socket", "[ap:AGY001]", "--db", str(db_path), "--json"],
        env=_agy_env(generation="1"),
    )
    assert rc_agy_gen == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "stale_generation"

    rc_agy_bind = oc_room.main(
        ["session-meta", "set", AGY_SID, "--socket", "[ap:AGY001]", "--db", str(db_path), "--json"],
        env=_agy_env(binding="wrong-agy-token"),
    )
    assert rc_agy_bind == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "binding_mismatch"

    rc_agy_ok = oc_room.main(
        ["session-meta", "set", AGY_SID, "--socket", "[ap:AGY001]", "--db", str(db_path), "--json"],
        env=_agy_env(),
    )
    assert rc_agy_ok == 0 and json.loads(capsys.readouterr().out)["data"]["socket"] == "[ap:AGY001]"

    # Lifecycle §4.3 / §8.1: a stopped caller keeps its I-3 authority.
    rc_closed = oc_room.main(
        ["session-meta", "set", "ses_closed", "--socket", "[ap:CLS001]", "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_closed"},
    )
    stopped_reply = json.loads(capsys.readouterr().out)
    assert rc_closed == 0
    assert stopped_reply["data"] == {"id": "ses_closed", "socket": "[ap:CLS001]", "declared": True}

    # Non-existent target -> exit 1, no_session_row.
    rc_missing = oc_room.main(
        ["session-meta", "set", "ses_does_not_exist", "--socket", "[ap:MIS001]", "--db", str(db_path), "--json"],
        env=_primary_env(),
    )
    assert rc_missing == 1 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_session_row"


def test_session_meta_set_rejects_uuid_and_invalid_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Strict vocab.parse_record_ap rejects bare 8-hex UUIDs, 36-char UUIDs, unbracketed cores, and bad CLI shapes."""
    db_path = _make_store(tmp_path)
    env = _primary_env()

    bad_sockets = (
        "9355f913",  # 8-hex Dock UUID trap: must NEVER become [ap:9355F913]
        "9355f913-1111-2222-3333-444444444444",
        "RFNE1V",
        "ap:RFNE1V",
        "[ap:ab]",
        "",
        "   ",
    )
    for bad in bad_sockets:
        rc = oc_room.main(
            ["session-meta", "set", PRIMARY_SID, "--socket", bad, "--db", str(db_path), "--json"],
            env=env,
        )
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["ok"] is False and out["error"]["code"] == "invalid_argument", (bad, rc, out)
        assert "invalid choice: 'session-meta'" not in out["error"]["message"], out

    for bad_target in ("", "   "):
        rc = oc_room.main(
            ["session-meta", "set", bad_target, "--socket", "[ap:RFNE1V]", "--db", str(db_path), "--json"],
            env=env,
        )
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["ok"] is False and out["error"]["code"] == "invalid_argument", (bad_target, rc, out)
        assert "non-empty session id" in out["error"]["message"], out

    bad_argvs = (
        ["session-meta", "set", PRIMARY_SID],
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:RFNE1V]", "--unknown-flag", "x"],
        ["session-meta", "get", PRIMARY_SID],
    )
    for argv in bad_argvs:
        rc = oc_room.main([*argv, "--db", str(db_path), "--json"], env=env)
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["ok"] is False and out["error"]["code"] == "invalid_argument", (argv, rc, out)

    assert _read_session(db_path, PRIMARY_SID)["data"]["socket"] is None


def test_session_meta_set_plain_text_presentation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Plain-text rendering shows declared vs already recorded cleanly, and conflict prints error without false ok line."""
    db_path = _make_store(tmp_path)
    env = _primary_env()

    rc1 = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:rfne1v]", "--db", str(db_path)],
        env=env,
    )
    out1 = capsys.readouterr().out.strip()
    assert rc1 == 0, out1
    assert out1.startswith(f"session:{PRIMARY_SID} · socket=[ap:RFNE1V] · declared · as of ")

    rc2 = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:RFNE1V]", "--db", str(db_path)],
        env=env,
    )
    out2 = capsys.readouterr().out.strip()
    assert rc2 == 0, out2
    assert out2.startswith(f"session:{PRIMARY_SID} · socket=[ap:RFNE1V] · already recorded · as of ")

    rc3 = oc_room.main(
        ["session-meta", "set", PRIMARY_SID, "--socket", "[ap:OTHER1]", "--db", str(db_path)],
        env=env,
    )
    out3 = capsys.readouterr().out.strip()
    assert rc3 == 5, out3
    assert "conflict:" in out3
    assert "already recorded · as of" not in out3
    assert "declared · as of" not in out3


# ------------------------------------------------------------------ Legacy recording [ap:P653SR] rev 2


def _make_legacy_store(
    tmp_path: Path,
    *,
    name: str = "legacy-recording.sqlite3",
    include_purge: bool = True,
) -> Path:
    db_path = tmp_path / name
    with Store.open(db_path, create=True) as st:
        ensure_state(st)
        ensure_optimizer(st)
        ensure_alloc(st)
        if include_purge:
            ensure_purge(st)
        ensure_mark(st)
        ensure_desk(st)
        ensure_supervision(st)
        ensure_operations(st)
        ensure_login(st)
        ensure_neon_gate(st)
        ensure_app(st)
        with st.write("state") as tx:
            tx.execute(
                "INSERT INTO cutover (id, boot_id, recorded_at) VALUES (1, 'boot-0', 100.0)"
            )
            tx.execute(
                """INSERT INTO programs (id, kind, title, lifecycle, notes_ap, excluded_families, started_at, started_by)
                   VALUES ('[ap:OLD001]', 'full', 'Legacy Sealed Candidate', NULL, NULL, '[]', 100.0, 'cutover'),
                          ('[ap:OLD002]', 'full', 'Legacy Open Candidate', NULL, NULL, '[]', 100.0, 'cutover'),
                          ('[ap:PRG001]', 'full', 'Active Program', 'open', NULL, '[]', 100.0, 'engine')"""
            )
            _seed_session(
                tx,
                PRIMARY_SID,
                engine="claude",
                role="manager",
                model="anthropic/claude-opus-5-5",
                generation=1,
                binding_sha256=_sha256(PRIMARY_TOK),
                seat="role:primary",
                seat_number=442,
                holds_seat=1,
                socket=None,
            )
            _seed_session(
                tx,
                "ses_non_primary",
                engine="opencode",
                role="worker",
                program="[ap:PRG001]",
                program_kind="program",
                socket=None,
            )
    return db_path


def _isolated_history_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> oc_history_settings.Settings:
    base = replace(oc_history_settings.load(), retention_days=7)
    private = asdict(base)
    for key, leaf in (
        ("archive_path", "archive.sqlite3"),
        ("export_dir", "exports"),
        ("originals_dir", "originals"),
        ("library_dir", "library"),
        ("lock_dir", "locks"),
        ("measure_dir", "measure"),
    ):
        private[key] = str(tmp_path / leaf)
    cfg = tmp_path / "session-history.json"
    cfg.write_text(json.dumps(private), encoding="utf-8")
    monkeypatch.setattr(oc_history_settings, "CONFIG_PATH", cfg)
    return oc_history_settings.load()


def test_legacy_recording_end_to_end_unblocks_planning_and_purge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec [ap:P653SR] rev 2 §4.2 proof: declare_program_kind + declare_transcript_path + seal/reopen unblock purge."""
    db_path = _make_legacy_store(tmp_path)
    settings = _isolated_history_settings(tmp_path, monkeypatch)
    con = oc_history.open_archive(settings.archive_path)

    aged = NOW - 10 * 86400.0
    cl_uuid = "11111111-2222-4333-8444-555555555555"
    s_cl = f"cc-{cl_uuid}"
    s_cl_missing = "cc-22222222-2222-4333-8444-555555555555"
    neon_cid = "aaaa1111-2222-4333-8444-555555555555"
    s_neon_tp = "agy-33333333-2222-4333-8444-555555555555"
    s_neon_empty = "agy-44444444-2222-4333-8444-555555555555"
    s_open = "ses_old_open_done"

    # Real Claude transcript file reachable via both canonical path and a symlinked projects dir.
    cl_real_dir = tmp_path / ".claude" / "projects" / "slug"
    cl_real_dir.mkdir(parents=True)
    cl_real_file = cl_real_dir / f"{cl_uuid}.jsonl"
    cl_real_file.write_text('{"type":"user","uuid":"u1","message":{"role":"user","content":"hi"}}\n', encoding="utf-8")
    cl_work = tmp_path / ".claude-work"
    cl_work.mkdir(parents=True)
    os.symlink(tmp_path / ".claude" / "projects", cl_work / "projects")
    symlink_dir_path = cl_work / "projects" / "slug" / f"{cl_uuid}.jsonl"

    # Real Neon transcript file inside brain/<cid>/.system_generated/logs/transcript_full.jsonl.
    agy_root = tmp_path / "antigravity"
    neon_tf = agy_root / "brain" / neon_cid / ".system_generated" / "logs" / "transcript_full.jsonl"
    neon_tf.parent.mkdir(parents=True)
    neon_tf.write_text('{"step_index":1,"type":"USER_INPUT","content":"hi"}\n', encoding="utf-8")

    # Isolated run_dir for s_neon_empty + synthetic proc/boot_id/cgroup.
    empty_run_dir = tmp_path / "run_dirs" / "neon_empty"
    empty_run_dir.mkdir(parents=True)
    (empty_run_dir / "meta.json").write_text("{}", encoding="utf-8")
    proc_root = tmp_path / "proc"
    boot_id_path = proc_root / "sys" / "kernel" / "random" / "boot_id"
    boot_id_path.parent.mkdir(parents=True)
    boot_id_path.write_text("boot-1\n", encoding="utf-8")
    cgroup_root = tmp_path / "cgroup"
    cgroup_root.mkdir(parents=True)
    claude_sessions_dir = tmp_path / ".claude" / "sessions"
    claude_sessions_dir.mkdir(parents=True)

    with Store.open(db_path, create=False) as st:
        with st.write("state") as tx:
            _seed_session(
                tx,
                s_cl,
                engine="claude",
                role="manager",
                generation=1,
                boot_id="boot-1",
                engine_session_id=cl_uuid,
                program=None,
                program_kind=None,
                transcript_path=None,
                live_state="stopped",
                started_at=aged - 3600.0,
                stopped_at=aged,
                last_activity_at=aged,
            )
            _seed_session(
                tx,
                s_cl_missing,
                engine="claude",
                role="Manager",
                generation=1,
                boot_id="boot-1",
                engine_session_id=None,
                program=None,
                program_kind="freestanding",
                transcript_path=None,
                live_state="stopped",
                started_at=aged - 3600.0,
                stopped_at=aged,
                last_activity_at=aged,
            )
            _seed_session(
                tx,
                s_neon_tp,
                engine="antigravity",
                role="worker",
                generation=1,
                boot_id="boot-1",
                engine_session_id=neon_cid,
                program="[ap:OLD001]",
                program_kind="program",
                transcript_path=None,
                live_state="stopped",
                started_at=aged - 3600.0,
                stopped_at=aged,
                last_activity_at=aged,
            )
            _seed_session(
                tx,
                s_neon_empty,
                engine="antigravity",
                role="worker",
                generation=1,
                boot_id=None,
                engine_session_id=None,
                program="[ap:OLD001]",
                program_kind="program",
                transcript_path=None,
                run_dir=str(empty_run_dir),
                live_state="stopped",
                started_at=aged - 3600.0,
                stopped_at=aged,
                last_activity_at=aged,
            )
            _seed_session(
                tx,
                s_open,
                engine="opencode",
                role="worker",
                generation=1,
                boot_id="boot-1",
                program="[ap:OLD002]",
                program_kind="program",
                stop_kind="done",
                live_state="stopped",
                started_at=aged - 3600.0,
                stopped_at=aged,
                last_activity_at=aged,
            )

    sources = oc_history.Sources()
    env = _primary_env()

    try:
        # 1. Pre-act assertions: planning predicate and Claude path resolver hold honestly.
        room = Room.open(db_path)
        try:
            assert history_trim._eval_planning_predicate(room, s_cl, retention_days=7, now=NOW)[0] == "program_not_recorded"
            assert (
                history_trim._eval_planning_predicate(room, s_neon_tp, retention_days=7, now=NOW)[0]
                == "program_lifecycle_not_recorded"
            )
            assert (
                history_trim._eval_planning_predicate(room, s_neon_empty, retention_days=7, now=NOW)[0]
                == "program_lifecycle_not_recorded"
            )
            assert (
                history_trim._eval_planning_predicate(room, s_open, retention_days=7, now=NOW)[0]
                == "program_lifecycle_not_recorded"
            )
            cl_facts_before = room.trim_facts(s_cl)["data"]
            with pytest.raises(history_trim.PurgeHold) as exc_info:
                history_trim._resolve_claude_rowed_paths(s_cl, cl_facts_before, None, con=con, sources=sources)
            assert exc_info.value.reason == "transcript_path_not_recorded"
        finally:
            room.store.close()

        # 2. Owner acts: declare_program_kind + declare_transcript_path + programs.seal + oc_room reopen.
        rc_pk1 = oc_room.main(
            ["session-meta", "set", s_cl, "--program-kind", "freestanding", "--db", str(db_path), "--json"],
            env=env,
        )
        p_pk1 = json.loads(capsys.readouterr().out)
        assert rc_pk1 == 0, p_pk1
        assert p_pk1["ok"] is True
        assert p_pk1["data"] == {"id": s_cl, "program_kind": "freestanding", "declared": True}

        rc_pk2 = oc_room.main(
            ["session-meta", "set", s_cl, "--program-kind", "freestanding", "--db", str(db_path), "--json"],
            env=env,
        )
        p_pk2 = json.loads(capsys.readouterr().out)
        assert rc_pk2 == 0 and p_pk2["data"] == {"id": s_cl, "program_kind": "freestanding", "declared": False}

        canonical_cl = os.path.realpath(str(cl_real_file))
        rc_tp1 = oc_room.main(
            ["session-meta", "set", s_cl, "--transcript-path", str(symlink_dir_path), "--db", str(db_path), "--json"],
            env=env,
        )
        p_tp1 = json.loads(capsys.readouterr().out)
        assert rc_tp1 == 0, p_tp1
        assert p_tp1["ok"] is True
        assert p_tp1["data"] == {"id": s_cl, "transcript_path": canonical_cl, "declared": True}
        assert _read_session(db_path, s_cl)["data"]["transcript_path"] == canonical_cl

        for repeat_path in (canonical_cl, str(symlink_dir_path)):
            rc_rep = oc_room.main(
                ["session-meta", "set", s_cl, "--transcript-path", repeat_path, "--db", str(db_path), "--json"],
                env=env,
            )
            p_rep = json.loads(capsys.readouterr().out)
            assert rc_rep == 0, p_rep
            assert p_rep["data"] == {"id": s_cl, "transcript_path": canonical_cl, "declared": False}

        canonical_neon = os.path.realpath(str(neon_tf))
        rc_ntp = oc_room.main(
            ["session-meta", "set", s_neon_tp, "--transcript-path", str(neon_tf), "--db", str(db_path), "--json"],
            env=env,
        )
        p_ntp = json.loads(capsys.readouterr().out)
        assert rc_ntp == 0, p_ntp
        assert p_ntp["data"] == {"id": s_neon_tp, "transcript_path": canonical_neon, "declared": True}

        # Seal [ap:OLD001] through existing owner programs.seal; reopen [ap:OLD002] through oc.sh room reopen.
        with Store.open(db_path, create=False) as st:
            with st.write(seal_write_modules()) as tx:
                seal_res = state_programs.seal(tx, id="[ap:OLD001]", env=env, now=NOW)
            assert seal_res["sealed"] is True

        rc_reopen = oc_room.main(
            ["reopen", "[ap:OLD002]", "--db", str(db_path), "--json"],
            env=env,
        )
        p_reopen = json.loads(capsys.readouterr().out)
        assert rc_reopen == 0, p_reopen
        assert p_reopen["data"]["reopened"] is True

        # 3. Post-act readiness & explicit --no-transcript verification.
        room = Room.open(db_path)
        try:
            assert history_trim._eval_planning_predicate(room, s_cl, retention_days=7, now=NOW)[0] is None
            assert history_trim._eval_planning_predicate(room, s_neon_tp, retention_days=7, now=NOW)[0] is None
            assert history_trim._eval_planning_predicate(room, s_open, retention_days=7, now=NOW)[0] is None
            assert (
                history_trim._eval_planning_predicate(room, s_neon_empty, retention_days=7, now=NOW)[0]
                == "engine_session_id_not_recorded"
            )

            cl_facts_after = room.trim_facts(s_cl)["data"]
            resolved_tp, resolved_rd = history_trim._resolve_claude_rowed_paths(
                s_cl, cl_facts_after, None, con=con, sources=sources
            )
            assert resolved_tp == canonical_cl
            assert resolved_rd is None
        finally:
            room.store.close()

        # s_cl_missing stays NULL and refuses declaration with conflict (esid=None).
        rc_cm = oc_room.main(
            ["session-meta", "set", s_cl_missing, "--transcript-path", canonical_cl, "--db", str(db_path), "--json"],
            env=env,
        )
        p_cm = json.loads(capsys.readouterr().out)
        assert rc_cm == 5 and p_cm["error"]["code"] == "conflict"
        assert _read_session(db_path, s_cl_missing)["data"]["transcript_path"] is None

        # Explicit --no-transcript purge of s_neon_empty succeeds through existing owner.
        with Store.open(db_path, create=False) as st:
            purge_res = history_trim.purge_one(
                s_neon_empty,
                con=con,
                settings=settings,
                sources=sources,
                store=st,
                antigravity_root=agy_root,
                proc_root=proc_root,
                claude_sessions_dir=claude_sessions_dir,
                tmp_root=tmp_path / "trim_tmp",
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
                no_transcript=True,
                env=env,
                require_caller=True,
                now=NOW,
            )
            assert purge_res["ok"] is True, purge_res
            assert purge_res["outcome"] == "purged"
            prow = Room.over(st).purge(s_neon_empty)
            assert prow["ok"] is True
            assert prow["data"]["state"] == "purged"
            assert str(prow["data"]["why"]).startswith("run_dir_only")
            assert not empty_run_dir.exists()
    finally:
        con.close()


def test_session_meta_program_kind_authority_conflicts_and_purge_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Enforces role:primary, program/seat/value conflicts, Room.purge guard, and text output on --program-kind."""
    db_path = _make_legacy_store(tmp_path)
    env = _primary_env()

    with Store.open(db_path, create=False) as st:
        with st.write("state") as tx:
            _seed_session(tx, "ses_free_null", program=None, program_kind=None, seat=None, live_state="stopped")
            _seed_session(tx, "ses_prog_linked", program="[ap:PRG001]", program_kind=None, seat=None, live_state="stopped")
            _seed_session(
                tx, "ses_prog_seated", program=None, program_kind=None, seat="program:[ap:PRG001]", live_state="stopped"
            )
            _seed_session(tx, "ses_kind_prog", program=None, program_kind="program", seat=None, live_state="stopped")
            _seed_session(tx, "ses_purged", program=None, program_kind=None, seat=None, live_state="stopped")
            _seed_session(tx, "ses_deleting", program=None, program_kind=None, seat=None, live_state="stopped")
            _seed_session(tx, "ses_pending", program=None, program_kind=None, seat=None, live_state="stopped")
        with st.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, members_json) VALUES "
                "('ses_purged', 'opencode', 'purged', '[]'), "
                "('ses_deleting', 'opencode', 'deleting', '[]'), "
                "('ses_pending', 'opencode', 'pending', NULL)"
            )

    # Non-primary (both another session and self) -> exit 3 no_authority.
    for caller_env in ({"OPENCODE_SESSION_ID": "ses_non_primary"}, {"OPENCODE_SESSION_ID": "ses_free_null"}):
        rc = oc_room.main(
            ["session-meta", "set", "ses_free_null", "--program-kind", "freestanding", "--db", str(db_path), "--json"],
            env=caller_env,
        )
        out = json.loads(capsys.readouterr().out)
        assert rc == 3 and out["error"]["code"] == "no_authority", (caller_env, rc, out)

    # Unattested env -> exit 3 no_identity.
    rc_noid = oc_room.main(
        ["session-meta", "set", "ses_free_null", "--program-kind", "freestanding", "--db", str(db_path), "--json"],
        env={},
    )
    assert rc_noid == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_identity"

    # Invalid value & mutually exclusive flags -> exit 2 invalid_argument.
    for bad_argv in (
        ["session-meta", "set", "ses_free_null", "--program-kind", "program"],
        ["session-meta", "set", "ses_free_null", "--program-kind", "freestanding", "--socket", "[ap:ABC123]"],
    ):
        rc_bad = oc_room.main([*bad_argv, "--db", str(db_path), "--json"], env=env)
        assert rc_bad == 2 and json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_argument"

    # Missing session -> exit 1 no_session_row.
    rc_miss = oc_room.main(
        ["session-meta", "set", "ses_missing_row", "--program-kind", "freestanding", "--db", str(db_path), "--json"],
        env=env,
    )
    assert rc_miss == 1 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_session_row"

    # Program-linked, program-seated, non-null non-freestanding, and deleting -> exit 5 conflict.
    for sid in ("ses_prog_linked", "ses_prog_seated", "ses_kind_prog", "ses_deleting"):
        rc_cf = oc_room.main(
            ["session-meta", "set", sid, "--program-kind", "freestanding", "--db", str(db_path), "--json"],
            env=env,
        )
        out_cf = json.loads(capsys.readouterr().out)
        assert rc_cf == 5 and out_cf["error"]["code"] == "conflict", (sid, rc_cf, out_cf)

    # Purged -> session_deleted (row stays NULL).
    rc_del = oc_room.main(
        ["session-meta", "set", "ses_purged", "--program-kind", "freestanding", "--db", str(db_path), "--json"],
        env=env,
    )
    out_del = json.loads(capsys.readouterr().out)
    assert rc_del == 1 and out_del["error"]["code"] == "session_deleted"
    assert _read_session(db_path, "ses_purged")["data"]["program_kind"] is None

    # Pending purge row is allowed; plain-text output reports declared then already recorded.
    rc_txt1 = oc_room.main(
        ["session-meta", "set", "ses_pending", "--program-kind", "freestanding", "--db", str(db_path)],
        env=env,
    )
    txt1 = capsys.readouterr().out.strip()
    assert rc_txt1 == 0 and txt1.startswith("session:ses_pending · program_kind=freestanding · declared · as of ")

    rc_txt2 = oc_room.main(
        ["session-meta", "set", "ses_pending", "--program-kind", "freestanding", "--db", str(db_path)],
        env=env,
    )
    txt2 = capsys.readouterr().out.strip()
    assert rc_txt2 == 0 and txt2.startswith("session:ses_pending · program_kind=freestanding · already recorded · as of ")

    # Absent purges table -> exit 5 unknown_coverage.
    db_no_purge = _make_legacy_store(tmp_path, name="no-purge-pk.sqlite3", include_purge=False)
    with Store.open(db_no_purge, create=False) as st:
        with st.write("state") as tx:
            _seed_session(tx, "ses_free_nopurge", program=None, program_kind=None, seat=None, live_state="stopped")
    rc_cov = oc_room.main(
        ["session-meta", "set", "ses_free_nopurge", "--program-kind", "freestanding", "--db", str(db_no_purge), "--json"],
        env=env,
    )
    out_cov = json.loads(capsys.readouterr().out)
    assert rc_cov == 5 and out_cov["error"]["code"] == "unknown_coverage"
    with Store.open(db_no_purge, create=False) as st:
        ensure_purge(st)
    assert _read_session(db_no_purge, "ses_free_nopurge")["data"]["program_kind"] is None


def test_session_meta_transcript_path_authority_validation_conflicts_and_purge_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Enforces exact-UUID regular-file proof, sole-writer delegation (spelling preservation), authority, and purge guard."""
    db_path = _make_legacy_store(tmp_path, name="tp-matrix.sqlite3")
    env = _primary_env()

    u_ok = "55555555-2222-4333-8444-555555555555"
    u_other = "66666666-2222-4333-8444-555555555555"
    u_hook = "77777777-2222-4333-8444-555555555555"
    cid_neon = "bbbb1111-2222-4333-8444-555555555555"
    cid_sym = "cccc1111-2222-4333-8444-555555555555"

    s_cl_ok = f"cc-{u_ok}"
    s_cl_bad_esid = f"cc-{u_other}"
    s_cl_no_gen = "cc-88888888-2222-4333-8444-555555555555"
    s_cl_purged = "cc-99999999-2222-4333-8444-555555555555"
    s_cl_deleting = "cc-aaaaaaaa-2222-4333-8444-555555555555"
    s_cl_hook = f"cc-{u_hook}"
    s_neon = "agy-bbbb1111-2222-4333-8444-555555555555"
    s_neon_sym = "agy-cccc1111-2222-4333-8444-555555555555"
    s_oc = "ses_opencode_tp"

    # Files on disk.
    cl_dir_a = tmp_path / "cl_a"
    cl_dir_b = tmp_path / "cl_b"
    cl_dir_a.mkdir(parents=True)
    cl_dir_b.mkdir(parents=True)
    f_ok_a = cl_dir_a / f"{u_ok}.jsonl"
    f_ok_b = cl_dir_b / f"{u_ok}.jsonl"
    f_wrong_name = cl_dir_a / f"{u_other}.jsonl"
    f_ok_a.write_text("{}\n", encoding="utf-8")
    f_ok_b.write_text("{}\n", encoding="utf-8")
    f_wrong_name.write_text("{}\n", encoding="utf-8")
    f_file_symlink = cl_dir_a / f"sym-{u_ok}.jsonl"
    os.symlink(f_ok_a, f_file_symlink)
    f_exact_file_symlink = tmp_path / "symfile" / f"{u_ok}.jsonl"
    f_exact_file_symlink.parent.mkdir(parents=True)
    os.symlink(f_ok_a, f_exact_file_symlink)

    # Hook-recorded symlink-dir spelling preservation fixture.
    hook_real = tmp_path / "hook_real" / "slug" / f"{u_hook}.jsonl"
    hook_real.parent.mkdir(parents=True)
    hook_real.write_text("{}\n", encoding="utf-8")
    os.symlink(tmp_path / "hook_real", tmp_path / "hook_link")
    hook_symlink_dir_path = tmp_path / "hook_link" / "slug" / f"{u_hook}.jsonl"

    # Neon valid & bad subpaths + symlink inside brain/<cid>/.
    neon_bad_subpath = tmp_path / "elsewhere" / "transcript_full.jsonl"
    neon_bad_subpath.parent.mkdir(parents=True)
    neon_bad_subpath.write_text("{}\n", encoding="utf-8")

    neon_good = tmp_path / "agy" / "brain" / cid_neon / ".system_generated" / "logs" / "transcript_full.jsonl"
    neon_good.parent.mkdir(parents=True)
    neon_good.write_text("{}\n", encoding="utf-8")

    neon_sym_target = tmp_path / "sym_target" / "brain" / cid_sym / ".system_generated" / "logs"
    neon_sym_target.mkdir(parents=True)
    (neon_sym_target / "transcript_full.jsonl").write_text("{}\n", encoding="utf-8")
    neon_sym_sg = tmp_path / "agy" / "brain" / cid_sym / ".system_generated"
    neon_sym_sg.mkdir(parents=True)
    os.symlink(neon_sym_target, neon_sym_sg / "logs")
    neon_sym_path = neon_sym_sg / "logs" / "transcript_full.jsonl"

    with Store.open(db_path, create=False) as st:
        with st.write("state") as tx:
            _seed_session(tx, s_cl_ok, engine="claude", generation=1, engine_session_id=u_ok, live_state="stopped")
            _seed_session(tx, s_cl_bad_esid, engine="claude", generation=1, engine_session_id=u_ok, live_state="stopped")
            _seed_session(
                tx, s_cl_no_gen, engine="claude", generation=None, engine_session_id="88888888-2222-4333-8444-555555555555",
                live_state="stopped",
            )
            _seed_session(
                tx, s_cl_purged, engine="claude", generation=1, engine_session_id="99999999-2222-4333-8444-555555555555",
                live_state="stopped",
            )
            _seed_session(
                tx, s_cl_deleting, engine="claude", generation=1, engine_session_id="aaaaaaaa-2222-4333-8444-555555555555",
                live_state="stopped",
            )
            _seed_session(
                tx,
                s_cl_hook,
                engine="claude",
                generation=1,
                engine_session_id=u_hook,
                transcript_path=str(hook_symlink_dir_path),
                live_state="stopped",
            )
            _seed_session(tx, s_neon, engine="antigravity", generation=1, engine_session_id=cid_neon, live_state="stopped")
            _seed_session(
                tx, s_neon_sym, engine="antigravity", generation=1, engine_session_id=cid_sym, live_state="stopped"
            )
            _seed_session(tx, s_oc, engine="opencode", generation=1, engine_session_id="oc-1", live_state="stopped")
        with st.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, members_json) VALUES "
                "(?, 'claude', 'purged', '[]'), (?, 'claude', 'deleting', '[]')",
                (s_cl_purged, s_cl_deleting),
            )

    # Non-primary -> exit 3 no_authority.
    rc_na = oc_room.main(
        ["session-meta", "set", s_cl_ok, "--transcript-path", str(f_ok_a), "--db", str(db_path), "--json"],
        env={"OPENCODE_SESSION_ID": "ses_non_primary"},
    )
    assert rc_na == 3 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_authority"

    # Invalid arguments -> exit 2 invalid_argument.
    invalid_cases = (
        (s_cl_ok, ""),
        (s_cl_ok, "   "),
        (s_cl_ok, f"relative/{u_ok}.jsonl"),
        (s_cl_ok, f"{f_ok_a}\n"),
        (s_cl_ok, str(tmp_path / f"missing-{u_ok}.jsonl")),
        (s_cl_ok, str(cl_dir_a)),
        (s_cl_ok, str(f_exact_file_symlink)),
        (s_cl_ok, str(f_wrong_name)),
        (s_oc, str(f_ok_a)),
        (s_neon, str(neon_bad_subpath)),
        (s_neon_sym, str(neon_sym_path)),
    )
    for sid, bad_path in invalid_cases:
        rc = oc_room.main(
            ["session-meta", "set", sid, "--transcript-path", bad_path, "--db", str(db_path), "--json"],
            env=env,
        )
        out = json.loads(capsys.readouterr().out)
        assert rc == 2 and out["error"]["code"] == "invalid_argument", (sid, bad_path, rc, out)

    # Missing session -> exit 1 no_session_row.
    rc_missing = oc_room.main(
        ["session-meta", "set", "cc-00000000-0000-0000-0000-000000000000", "--transcript-path", str(f_ok_a), "--db", str(db_path), "--json"],
        env=env,
    )
    assert rc_missing == 1 and json.loads(capsys.readouterr().out)["error"]["code"] == "no_session_row"

    # Conflicts: mismatched esid, NULL generation, deleting purge row -> exit 5 conflict.
    for sid, p in (
        (s_cl_bad_esid, f_wrong_name),
        (s_cl_no_gen, f_ok_a),
        (s_cl_deleting, f_ok_a),
    ):
        rc_cf = oc_room.main(
            ["session-meta", "set", sid, "--transcript-path", str(p), "--db", str(db_path), "--json"],
            env=env,
        )
        out_cf = json.loads(capsys.readouterr().out)
        assert rc_cf == 5 and out_cf["error"]["code"] == "conflict", (sid, rc_cf, out_cf)

    # Purged -> session_deleted.
    rc_del = oc_room.main(
        ["session-meta", "set", s_cl_purged, "--transcript-path", str(f_ok_a), "--db", str(db_path), "--json"],
        env=env,
    )
    assert rc_del == 1 and json.loads(capsys.readouterr().out)["error"]["code"] == "session_deleted"

    # Record f_ok_a via plain text, then confirm different existing file f_ok_b conflicts (exit 5) without overwrite.
    canon_a = os.path.realpath(str(f_ok_a))
    rc_ok = oc_room.main(
        ["session-meta", "set", s_cl_ok, "--transcript-path", str(f_ok_a), "--db", str(db_path)],
        env=env,
    )
    txt_ok = capsys.readouterr().out.strip()
    assert rc_ok == 0 and txt_ok.startswith(f"session:{s_cl_ok} · transcript_path={canon_a} · declared · as of ")

    rc_repeat = oc_room.main(
        ["session-meta", "set", s_cl_ok, "--transcript-path", str(f_ok_a), "--db", str(db_path)],
        env=env,
    )
    txt_rep = capsys.readouterr().out.strip()
    assert rc_repeat == 0 and txt_rep.startswith(f"session:{s_cl_ok} · transcript_path={canon_a} · already recorded · as of ")

    rc_diff = oc_room.main(
        ["session-meta", "set", s_cl_ok, "--transcript-path", str(f_ok_b), "--db", str(db_path), "--json"],
        env=env,
    )
    out_diff = json.loads(capsys.readouterr().out)
    assert rc_diff == 5 and out_diff["error"]["code"] == "conflict"
    assert _read_session(db_path, s_cl_ok)["data"]["transcript_path"] == canon_a

    # Live hook spelling preserved on samefile repeat (unconditional delegation to record_transcript_path).
    rc_hook = oc_room.main(
        ["session-meta", "set", s_cl_hook, "--transcript-path", str(hook_real), "--db", str(db_path), "--json"],
        env=env,
    )
    out_hook = json.loads(capsys.readouterr().out)
    assert rc_hook == 0, out_hook
    assert out_hook["data"] == {
        "id": s_cl_hook,
        "transcript_path": str(hook_symlink_dir_path),
        "declared": False,
    }
    assert _read_session(db_path, s_cl_hook)["data"]["transcript_path"] == str(hook_symlink_dir_path)

    # Absent purges table -> exit 5 unknown_coverage.
    db_no_purge = _make_legacy_store(tmp_path, name="no-purge-tp.sqlite3", include_purge=False)
    with Store.open(db_no_purge, create=False) as st:
        with st.write("state") as tx:
            _seed_session(tx, s_cl_ok, engine="claude", generation=1, engine_session_id=u_ok, live_state="stopped")
    rc_cov = oc_room.main(
        ["session-meta", "set", s_cl_ok, "--transcript-path", str(f_ok_a), "--db", str(db_no_purge), "--json"],
        env=env,
    )
    out_cov = json.loads(capsys.readouterr().out)
    assert rc_cov == 5 and out_cov["error"]["code"] == "unknown_coverage"
    with Store.open(db_no_purge, create=False) as st:
        ensure_purge(st)
    assert _read_session(db_no_purge, s_cl_ok)["data"]["transcript_path"] is None

    # Direct Python owner API smoke check (confirming declare_transcript_path also validates without CLI pre-check).
    with Store.open(db_path, create=False) as st:
        with st.write("state") as tx:
            with pytest.raises(state_sessions.StateRefused) as direct_err:
                state_sessions.declare_transcript_path(
                    tx, session=s_neon, transcript_path=str(tmp_path / "does-not-exist.jsonl"), env=env
                )
            assert direct_err.value.code == "invalid_argument"
            ok_direct = state_sessions.declare_transcript_path(
                tx, session=s_neon, transcript_path=str(neon_good), env=env
            )
            assert ok_direct == {"id": s_neon, "transcript_path": os.path.realpath(str(neon_good)), "declared": True}
