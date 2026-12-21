"""Real-boundary regression tests for `oc.sh room session-meta set <S> --socket [ap:X]` ([ap:ZWC7ER])."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import oc_optimizer as O
import oc_room
import oc_seat_posture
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
