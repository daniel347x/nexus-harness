"""Unit 8 O11 contract tests for `scripts/oc_delete_guard.py`, `config/delete-guard.json`, and N-3/I-15/call-ID seams.

Proves all 5 locked contract tests from Unit 8 §15 (`15-s15:327-328`):
- `test_no_row_judged_by_path_rules`
- `test_mode_row_read_and_not_known_enforces`
- `test_bridge_crash_exits_nonzero`
- `test_mode_json_and_backup_entry_gone` (honest check of `config/backup.json` too — O7 expected-red until O7 removes line 266)
- `test_denial_notice_keyed_by_call_id`
plus CLI/status/check/retired-verb proofs.

Runs strictly on `Store.memory()` and `tmp_path` with zero live stores and zero fake repo modules.
"""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any

import pytest

from claude_headless import delete_guard as guard
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.operations import ensure as operations_ensure, set_delete_guard_mode
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema
import oc_delete_guard

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
FIXTURE_ENV = {"home": "/home/tester", "repos": "/mnt/e/__daniel347x/__Dan_Root/__repos"}


def _make_full_store(path: Path | None = None) -> Store:
    store = Store.memory() if path is None else Store.open(path)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    return store


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    socket: str | None = None,
) -> None:
    tx.execute(
        "INSERT INTO sessions ("
        "  id, engine, program, socket, parent, role, seat, seat_number, holds_seat,"
        "  covered_seq, close_on_done"
        ") VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, 0, 0)",
        (sid, engine, program, socket, role, seat, seat_number, holds_seat),
    )


def _run_bridge(
    payload: str | dict[str, Any],
    *,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    store: Store | None = None,
    db_path: Path | None = None,
    env: dict[str, str] | None = None,
    decisions_dir: Path | None = None,
    config_path: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    monkeypatch.setattr(oc_delete_guard.sys, "stdin", io.StringIO(raw))
    args = argparse.Namespace(
        db=str(db_path) if db_path is not None else None,
        decisions_dir=str(decisions_dir) if decisions_dir is not None else None,
    )
    rc = oc_delete_guard.cmd_bridge(
        args,
        store=store,
        env=env,
        decisions_dir=decisions_dir,
        config_path=config_path,
    )
    out = capsys.readouterr().out.strip()
    return rc, json.loads(out)


def test_no_row_judged_by_path_rules(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """I-15 single Room.session_chain read: no_row is judged by path rules (never allowed); unknown_coverage/not_known denies in enforce."""
    store = _make_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "ses_rowed", role="worker", program="[ap:T9Z3NQ]", socket="[ap:SOCK01]")
        set_delete_guard_mode(store, mode="enforce", expected_version=0, caller="mgr-1", env={}, now=100.0)

        chain_calls: list[list[str]] = []
        orig_session_chain = Room.session_chain

        def tracked_session_chain(self: Room, ids: Any, *, tx: Any = None) -> dict[str, Any]:
            chain_calls.append(list(ids))
            return orig_session_chain(self, ids, tx=tx)

        monkeypatch.setattr(Room, "session_chain", tracked_session_chain)

        # 1. no_row + dangerous delete -> Room.session_chain called ONCE, refused by path rules with Desk/primary/latency wording.
        rc, ans = _run_bridge(
            {
                "command": 'rm -rf "$HOME"',
                "cwd": "/tmp",
                "session": "ses_unrowed",
                "chain": ["ses_unrowed"],
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc == 0
        assert chain_calls == [["ses_unrowed"]]
        assert ans["deny"] is True
        assert ans["outcome"] == "refused"
        assert ans["lineage"]["coverage"] == "no_row"
        assert ans["lineage"]["found"] is False
        assert 'oc.sh ask "role:desk"' in ans["message"]
        assert "--manager primary" in ans["message"]
        assert "10-minute" in ans["message"]

        # 2. no_row + safe temp delete -> Room.session_chain called ONCE, allowed by path rules.
        chain_calls.clear()
        rc_ok, ans_ok = _run_bridge(
            {
                "command": "rm -rf /tmp/ok",
                "cwd": "/tmp",
                "session": "ses_unrowed",
                "chain": ["ses_unrowed"],
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_ok == 0
        assert chain_calls == [["ses_unrowed"]]
        assert ans_ok["deny"] is False
        assert ans_ok["outcome"] == "pass"

        # 3. Rowed ancestor in chain -> single Room.session_chain call hits ses_rowed and path rules still refuse dangerous delete.
        chain_calls.clear()
        rc_row, ans_row = _run_bridge(
            {
                "command": 'rm -rf "$HOME"',
                "cwd": "/tmp",
                "session": "ses_child",
                "chain": ["ses_child", "ses_rowed"],
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_row == 0
        assert chain_calls == [["ses_child", "ses_rowed"]]
        assert ans_row["deny"] is True
        assert ans_row["lineage"]["coverage"] == "rowed"
        assert ans_row["lineage"]["id"] == "ses_rowed"

        # 4. unknown_coverage / not_known denies in enforce even for an otherwise allowed path.
        for cov in ("unknown_coverage", "not_known"):
            rc_unk, ans_unk = _run_bridge(
                {
                    "command": "rm -rf /tmp/ok",
                    "cwd": "/tmp",
                    "session": "ses_x",
                    "chain": None,
                    "context": {"coverage": cov, "message": f"simulated {cov}"},
                    "backend": "opencode",
                    "environment": FIXTURE_ENV,
                },
                monkeypatch=monkeypatch,
                capsys=capsys,
                store=store,
                env={},
                decisions_dir=tmp_path / "decisions",
            )
            assert rc_unk == 0
            assert ans_unk["deny"] is True
            assert ans_unk["outcome"] == "refused_unknown_coverage"
            assert cov in ans_unk["message"]

        # 5. Missing/unreadable engine DB yields unknown_coverage on chain and denies in enforce.
        rc_missing, ans_missing = _run_bridge(
            {
                "command": "rm -rf /tmp/ok",
                "cwd": "/tmp",
                "session": "ses_unrowed",
                "chain": ["ses_unrowed"],
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            db_path=tmp_path / "nonexistent-engine.sqlite3",
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_missing == 0
        assert ans_missing["deny"] is True
        assert ans_missing["outcome"] == "refused_unknown_coverage"
        assert ans_missing["mode_status"] == "not known"
    finally:
        store.close()


def test_mode_row_read_and_not_known_enforces(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """N-3 delete_guard_mode controls CLI/guard/bridge via role:primary CAS; absent/unreadable reports not known and enforces."""
    store = _make_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "wkr-1", role="worker")

        # 1. Absent row (not_found): mode reads 'not known', enforcing fail-closed saying why.
        rc_read = oc_delete_guard.cmd_mode(
            argparse.Namespace(mode=None, expected_version=None, json=False, db=None),
            store=store,
        )
        out_read = capsys.readouterr().out
        assert rc_read == 0
        assert "not known" in out_read and "not_found" in out_read and "enforcing fail-closed" in out_read

        eff_mode, reason = guard.read_mode(store=store)
        assert eff_mode == "enforce" and reason is not None and "not_found" in reason

        rc_b0, ans_b0 = _run_bridge(
            {"command": 'rm -rf "$HOME"', "cwd": "/tmp", "session": "wkr-1", "environment": FIXTURE_ENV},
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_b0 == 0
        assert ans_b0["deny"] is True
        assert ans_b0["mode"] == "enforce"
        assert ans_b0["mode_status"] == "not known"
        assert "delete_guard_mode is not known" in ans_b0["message"]
        assert "enforcing fail-closed" in ans_b0["message"]

        # 2. Non-primary write refuses no_authority (exit 4); stale CAS version refuses version_conflict (exit 4).
        rc_na = oc_delete_guard.cmd_mode(
            argparse.Namespace(mode="shadow", expected_version=None, json=False, db=None),
            store=store,
            env={"OPENCODE_SESSION_ID": "wkr-1"},
        )
        err_na = capsys.readouterr().err
        assert rc_na == 4 and "no_authority" in err_na

        rc_stale0 = oc_delete_guard.cmd_mode(
            argparse.Namespace(mode="shadow", expected_version=9, json=False, db=None),
            store=store,
            env={"OPENCODE_SESSION_ID": "mgr-1"},
        )
        err_stale0 = capsys.readouterr().err
        assert rc_stale0 == 4 and "version_conflict" in err_stale0

        # 3. Primary writes shadow -> v1, off -> v2, enforce -> v3 and live guard honors each.
        rc_s = oc_delete_guard.cmd_mode(
            argparse.Namespace(mode="shadow", expected_version=None, json=False, db=None),
            store=store,
            env={"OPENCODE_SESSION_ID": "mgr-1"},
        )
        out_s = capsys.readouterr().out
        assert rc_s == 0 and "shadow" in out_s and "version 1" in out_s and "mgr-1" in out_s

        rc_bs, ans_bs = _run_bridge(
            {"command": 'rm -rf "$HOME"', "cwd": "/tmp", "session": "wkr-1", "environment": FIXTURE_ENV},
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_bs == 0 and ans_bs["deny"] is False and ans_bs["mode"] == "shadow"
        assert ans_bs["outcome"] == "would_refuse" and ans_bs["mode_status"] == "recorded"

        # Stale expected_version=0 now refuses version_conflict.
        rc_dup = oc_delete_guard.cmd_mode(
            argparse.Namespace(mode="off", expected_version=0, json=False, db=None),
            store=store,
            env={"OPENCODE_SESSION_ID": "mgr-1"},
        )
        assert rc_dup == 4 and "version_conflict" in capsys.readouterr().err

        rc_o = oc_delete_guard.cmd_mode(
            argparse.Namespace(mode="off", expected_version=None, json=False, db=None),
            store=store,
            env={"OPENCODE_SESSION_ID": "mgr-1"},
        )
        assert rc_o == 0 and "version 2" in capsys.readouterr().out
        assert guard.check('rm -rf "$HOME"', "/tmp", session="wkr-1", store=store, env=guard.Env(**FIXTURE_ENV)) is None

        rc_bo, ans_bo = _run_bridge(
            {"command": 'rm -rf "$HOME"', "cwd": "/tmp", "session": "wkr-1", "environment": FIXTURE_ENV},
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_bo == 0 and ans_bo["deny"] is False and ans_bo["mode"] == "off" and ans_bo["mode_status"] == "recorded"

        rc_e = oc_delete_guard.cmd_mode(
            argparse.Namespace(mode="enforce", expected_version=None, json=True, db=None),
            store=store,
            env={"OPENCODE_SESSION_ID": "mgr-1"},
        )
        row_e = json.loads(capsys.readouterr().out)
        assert rc_e == 0 and row_e["mode"] == "enforce" and row_e["version"] == 3 and row_e["set_by"] == "mgr-1"

        rc_be, ans_be = _run_bridge(
            {"command": 'rm -rf "$HOME"', "cwd": "/tmp", "session": "wkr-1", "environment": FIXTURE_ENV},
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_be == 0 and ans_be["deny"] is True and ans_be["mode"] == "enforce" and ans_be["mode_status"] == "recorded"
        assert "delete_guard_mode is not known" not in ans_be["message"]

        # 4. Absent operations table (unknown_coverage) -> cmd_mode read exits non-zero and guard enforces fail-closed.
        bare = Store.memory()
        state_schema.ensure(bare)
        try:
            rc_uc = oc_delete_guard.cmd_mode(
                argparse.Namespace(mode=None, expected_version=None, json=False, db=None),
                store=bare,
            )
            out_uc = capsys.readouterr().out
            assert rc_uc == 1 and "not known" in out_uc and "unknown_coverage" in out_uc
            dec_uc = guard.check('rm -rf "$HOME"', "/tmp", session="wkr-1", store=bare, env=guard.Env(**FIXTURE_ENV))
            assert dec_uc is not None and dec_uc.deny is True
            assert dec_uc.record["mode_status"] == "not known"
            assert "unknown_coverage" in dec_uc.message
        finally:
            bare.close()
    finally:
        store.close()


def test_bridge_crash_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Malformed stdin, judge_only crash, or check crash emits named denial JSON and exits non-zero (never 0)."""
    # 1. Malformed JSON stdin.
    rc1, ans1 = _run_bridge("{not json", monkeypatch=monkeypatch, capsys=capsys)
    assert rc1 != 0 and ans1["deny"] is True and ans1["outcome"] == "guard_error"

    # 2. Empty stdin.
    rc2, ans2 = _run_bridge("", monkeypatch=monkeypatch, capsys=capsys)
    assert rc2 != 0 and ans2["deny"] is True and ans2["outcome"] == "guard_error"

    # 3. Non-object JSON stdin.
    rc3, ans3 = _run_bridge("[]", monkeypatch=monkeypatch, capsys=capsys)
    assert rc3 != 0 and ans3["deny"] is True and ans3["outcome"] == "guard_error"

    # 4. judge_only crash exits non-zero with named error.
    def boom_judge(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("judge crashed hard")

    monkeypatch.setattr(guard, "judge", boom_judge)
    rc4, ans4 = _run_bridge(
        {"command": 'rm -rf "$HOME"', "cwd": "/tmp", "judge_only": True, "environment": FIXTURE_ENV},
        monkeypatch=monkeypatch,
        capsys=capsys,
    )
    assert rc4 != 0
    assert ans4["refuse"] is True and ans4["deny"] is True
    assert ans4["error"] == "RuntimeError" and "judge crashed hard" in ans4["message"]

    # 5. Live check crash exits non-zero with named denial JSON.
    def boom_check(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("check crashed hard")

    monkeypatch.setattr(guard, "check", boom_check)
    store = _make_full_store()
    try:
        rc5, ans5 = _run_bridge(
            {"command": 'rm -rf "$HOME"', "cwd": "/tmp", "session": "ses_1", "environment": FIXTURE_ENV},
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc5 != 0
        assert ans5["deny"] is True and ans5["outcome"] == "guard_error"
        assert ans5["code"] == "RuntimeError" and "check crashed hard" in ans5["message"]
    finally:
        store.close()


def test_mode_json_and_backup_entry_gone() -> None:
    """mode.json and retired static mode/reviewer keys are gone from O11 files and config/backup.json (O7 owns backup.json:266)."""
    for rel in (
        "scripts/oc_delete_guard.py",
        "config/delete-guard.json",
        "scripts/claude_headless/delete_guard.py",
        "plugins/delete-guard.ts",
    ):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "mode.json" not in text, f"retired mode.json still present in {rel}"

    cfg = json.loads((REPO / "config/delete-guard.json").read_text(encoding="utf-8"))
    for retired_key in (
        "mode",
        "allow_window_minutes",
        "deny_hold_hours",
        "review_in_shadow",
        "max_reviews_per_hour",
        "review_stale_minutes",
        "review_timeout_seconds",
        "reviewer",
        "log_max_bytes",
    ):
        assert retired_key not in cfg, f"retired key {retired_key!r} still in config/delete-guard.json"
    for static_key in (
        "protected_abs",
        "protected_home_rel",
        "dangerous_abs",
        "drive_root_pattern",
        "managed_home_rel",
    ):
        assert static_key in cfg, f"required static path key {static_key!r} missing from config/delete-guard.json"

    backup_text = (REPO / "config/backup.json").read_text(encoding="utf-8")
    assert "mode.json" not in backup_text, "config/backup.json still lists retired delete-guard/mode.json (O7 seam)"


def test_denial_notice_keyed_by_call_id(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Denial notice commits once per delete-guard:<session>:<call_id> strictly under I-3 attestation (zero command hash, zero invented sender)."""
    store = _make_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "desk-1", role="standing", seat="role:desk", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_worker", role="worker")
        set_delete_guard_mode(store, mode="enforce", expected_version=0, caller="mgr-1", env={}, now=200.0)
        worker_env = {"OPENCODE_SESSION_ID": "ses_worker"}

        # 1. Direct send_denial_notice commits notice to role:desk keyed delete-guard:<session>:<call_id>.
        r1 = oc_delete_guard.send_denial_notice(
            store,
            session="ses_worker",
            call_id="call_001",
            command_summary='rm -rf "$HOME"',
            refusal={"form": "rm -r", "target": '"$HOME"', "reason": "home folder"},
            cwd="/tmp",
            env=worker_env,
            now=201.0,
        )
        assert r1["sent"] is True and r1["created"] is True
        assert r1["key"] == "delete-guard:ses_worker:call_001"
        assert r1["sender"] == "ses_worker"

        row1 = Room.over(store).message_by_key("delete-guard:ses_worker:call_001")
        assert row1["ok"] is True
        assert row1["data"]["id"] == r1["message_id"]
        assert row1["data"]["kind"] == "notice"
        assert row1["data"]["to"] == "role:desk"
        assert row1["data"]["sender"] == "ses_worker"

        # 2. Retry with identical call_id is idempotent (created=False, same message_id).
        r1_dup = oc_delete_guard.send_denial_notice(
            store,
            session="ses_worker",
            call_id="call_001",
            command_summary='rm -rf "$HOME"',
            refusal={"form": "rm -r", "target": '"$HOME"', "reason": "home folder"},
            cwd="/tmp",
            env=worker_env,
            now=202.0,
        )
        assert r1_dup["sent"] is True and r1_dup["created"] is False and r1_dup["message_id"] == r1["message_id"]

        # 3. New call_id for the IDENTICAL command creates a second distinct notice.
        r2 = oc_delete_guard.send_denial_notice(
            store,
            session="ses_worker",
            call_id="call_002",
            command_summary='rm -rf "$HOME"',
            refusal={"form": "rm -r", "target": '"$HOME"', "reason": "home folder"},
            cwd="/tmp",
            env=worker_env,
            now=203.0,
        )
        assert r2["sent"] is True and r2["created"] is True
        assert r2["key"] == "delete-guard:ses_worker:call_002"
        assert r2["message_id"] != r1["message_id"]
        assert Room.over(store).message_by_key("delete-guard:ses_worker:call_002")["ok"] is True

        # 4. Missing or blank call_id / session refuses invalid_argument (NEVER hashes command text).
        for bad_call in (None, "", "   "):
            with pytest.raises(StateRefused) as exc_cid:
                oc_delete_guard.send_denial_notice(
                    store,
                    session="ses_worker",
                    call_id=bad_call,
                    command_summary='rm -rf "$HOME"',
                    refusal={"reason": "home"},
                    cwd="/tmp",
                    env=worker_env,
                )
            assert exc_cid.value.code == "invalid_argument"

        with pytest.raises(StateRefused) as exc_ses:
            oc_delete_guard.send_denial_notice(
                store,
                session="  ",
                call_id="call_003",
                command_summary='rm -rf "$HOME"',
                refusal={"reason": "home"},
                cwd="/tmp",
                env=worker_env,
            )
        assert exc_ses.value.code == "invalid_argument"

        # 5. Missing I-3 identity refuses no_identity (zero invented sender).
        with pytest.raises(StateRefused) as exc_noid:
            oc_delete_guard.send_denial_notice(
                store,
                session="ses_worker",
                call_id="call_004",
                command_summary='rm -rf "$HOME"',
                refusal={"reason": "home"},
                cwd="/tmp",
                env={},
            )
        assert exc_noid.value.code == "no_identity"

        # 6. cmd_bridge denial with I-3 attested env + native call_id commits the notice; without I-3 env still denies and reports not_attested / no_identity.
        rc_b1, ans_b1 = _run_bridge(
            {
                "command": 'rm -rf "$HOME"',
                "cwd": "/tmp",
                "session": "ses_worker",
                "chain": ["ses_worker"],
                "call_id": "call_bridge_1",
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env=worker_env,
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_b1 == 0 and ans_b1["deny"] is True
        assert ans_b1["notice"]["sent"] is True
        assert ans_b1["notice"]["key"] == "delete-guard:ses_worker:call_bridge_1"
        assert Room.over(store).message_by_key("delete-guard:ses_worker:call_bridge_1")["ok"] is True

        rc_b2, ans_b2 = _run_bridge(
            {
                "command": 'rm -rf "$HOME"',
                "cwd": "/tmp",
                "session": "ses_worker",
                "chain": ["ses_worker"],
                "call_id": "call_bridge_unattested",
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env={},
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_b2 == 0 and ans_b2["deny"] is True
        assert ans_b2["notice"]["sent"] is False
        assert ans_b2["notice"]["status"] == "not_attested"
        assert ans_b2["notice"]["code"] == "no_identity"
        assert Room.over(store).message_by_key("delete-guard:ses_worker:call_bridge_unattested")["code"] == "not_found"
    finally:
        store.close()


def test_status_no_swallow_check_no_cli_check_and_retired_verbs_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """cmd_status fails loudly on corrupt decisions, cmd_check passes session=None (no fabricated session), and retired verbs exit 2."""
    store = _make_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
        set_delete_guard_mode(store, mode="enforce", expected_version=0, caller="mgr-1", env={}, now=300.0)

        decisions_dir = tmp_path / "decisions"
        # Clean empty decisions dir -> active count 0, exit 0.
        rc_ok = oc_delete_guard.cmd_status(
            argparse.Namespace(json=False, db=None, decisions_dir=None),
            store=store,
            decisions_dir=decisions_dir,
        )
        out_ok = capsys.readouterr().out
        assert rc_ok == 0
        assert "delete guard: enforce" in out_ok
        assert "active delete decisions: 0" in out_ok

        # Corrupt active decision file -> raises loudly from active_delete_decisions and cmd_status exits 1 reporting not known.
        active_dir = decisions_dir / "active"
        active_dir.mkdir(parents=True)
        (active_dir / "broken.json").write_text("{corrupt", encoding="utf-8")
        with pytest.raises(guard.BackupDecisionStoreError, match="broken.json"):
            oc_delete_guard.active_delete_decisions(decisions_dir)

        rc_bad = oc_delete_guard.cmd_status(
            argparse.Namespace(json=False, db=None, decisions_dir=None),
            store=store,
            decisions_dir=decisions_dir,
        )
        out_bad = capsys.readouterr().out
        assert rc_bad == 1
        assert "active delete decisions: not known" in out_bad and "broken.json" in out_bad

        # cmd_check --with-decisions passes session=None (never fabricated 'cli-check').
        seen_sessions: list[Any] = []
        orig_check = guard.check

        def spy_check(*a: Any, **k: Any) -> Any:
            seen_sessions.append(k.get("session"))
            return orig_check(*a, **k)

        monkeypatch.setattr(guard, "check", spy_check)
        (active_dir / "broken.json").unlink()
        rc_chk = oc_delete_guard.cmd_check(
            argparse.Namespace(cwd="/tmp", with_decisions=True, db=None, decisions_dir=None, command=["rm", "-rf", "/tmp/ok"]),
            store=store,
            decisions_dir=decisions_dir,
        )
        chk_payload = json.loads(capsys.readouterr().out)
        assert rc_chk == 0 and chk_payload["deny"] is False and seen_sessions == [None]

        # Retired verbs and flags rejected with argparse exit 2.
        for bad_argv in (["wait", "R0001"], ["review", "R0001"], ["mode", "enforce", "--by", "dan"]):
            with pytest.raises(SystemExit) as exc_sys:
                oc_delete_guard.main(bad_argv)
            assert exc_sys.value.code == 2
            capsys.readouterr()
    finally:
        store.close()


def test_bridge_managed_refusal_suppresses_desk_notice_and_send_denial_notice_body_is_truthful(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """OpenCode cmd_bridge routes notice emission through delete_guard.check (0 Desk notices on managed; danger still notifies with truthful body)."""
    store = _make_full_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "desk-1", role="standing", seat="role:desk", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_worker", role="worker")
        set_delete_guard_mode(store, mode="enforce", expected_version=0, caller="mgr-1", env={}, now=400.0)
        worker_env = {"OPENCODE_SESSION_ID": "ses_worker"}

        # 1. Managed target through real cmd_bridge: denies with purge hint, notice is None, zero messages rows.
        managed_path = f"{FIXTURE_ENV['home']}/.gemini/antigravity-cli/brain/abc/scratch"
        rc_mgd, ans_mgd = _run_bridge(
            {
                "command": f"rm -rf {managed_path}",
                "cwd": "/tmp",
                "session": "ses_worker",
                "chain": ["ses_worker"],
                "call_id": "call_bridge_managed_1",
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env=worker_env,
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_mgd == 0
        assert ans_mgd["deny"] is True
        assert ans_mgd["outcome"] == "refused"
        assert ans_mgd["notice"] is None
        assert "oc.sh history purge --key K [--apply]" in ans_mgd["message"]
        assert "oc.sh backup decide" not in ans_mgd["message"]
        assert 'oc.sh ask "role:desk"' not in ans_mgd["message"]
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # 2. Protected-root danger delete through real cmd_bridge still commits its Desk notice with truthful body.
        rc_dng, ans_dng = _run_bridge(
            {
                "command": 'rm -rf "$HOME"',
                "cwd": "/tmp",
                "session": "ses_worker",
                "chain": ["ses_worker"],
                "call_id": "call_bridge_danger_1",
                "backend": "opencode",
                "environment": FIXTURE_ENV,
            },
            monkeypatch=monkeypatch,
            capsys=capsys,
            store=store,
            env=worker_env,
            decisions_dir=tmp_path / "decisions",
        )
        assert rc_dng == 0 and ans_dng["deny"] is True
        assert ans_dng["notice"]["sent"] is True
        assert ans_dng["notice"]["key"] == "delete-guard:ses_worker:call_bridge_danger_1"
        row_dng = Room.over(store).message_by_key("delete-guard:ses_worker:call_bridge_danger_1")
        assert row_dng["ok"] is True
        assert "Review with `oc.sh backup decide`" not in row_dng["data"]["body"]
        assert "Protected root — cannot be approved via `oc.sh backup decide`" in row_dng["data"]["body"]
        assert "`oc.sh room answer M-<n> --file F`" in row_dng["data"]["body"]

        # 3. Direct send_denial_notice body wording per refusal code.
        oc_delete_guard.send_denial_notice(
            store,
            session="ses_worker",
            call_id="call_direct_danger",
            command_summary='rm -rf "$HOME"',
            refusal={"code": "danger", "form": "rm -r", "target": '"$HOME"', "reason": "home folder"},
            cwd="/tmp",
            env=worker_env,
            now=401.0,
        )
        body_danger = Room.over(store).message_by_key("delete-guard:ses_worker:call_direct_danger")["data"]["body"]
        assert "Review with `oc.sh backup decide`" not in body_danger
        assert "Protected root — cannot be approved via `oc.sh backup decide`" in body_danger

        oc_delete_guard.send_denial_notice(
            store,
            session="ses_worker",
            call_id="call_direct_managed",
            command_summary=f"rm -rf {managed_path}",
            refusal={"code": "managed", "form": "rm -r", "target": managed_path, "reason": "overlaps managed store"},
            cwd="/tmp",
            env=worker_env,
            now=402.0,
        )
        body_managed = Room.over(store).message_by_key("delete-guard:ses_worker:call_direct_managed")["data"]["body"]
        assert "Review with `oc.sh backup decide`" not in body_managed
        assert "History-managed store — cannot be approved via `oc.sh backup decide`" in body_managed
        assert "oc.sh history purge --key K [--apply]" in body_managed

        oc_delete_guard.send_denial_notice(
            store,
            session="ses_worker",
            call_id="call_direct_default",
            command_summary="rm -rf ~/.config/other",
            refusal={"code": "default", "form": "rm -r", "target": "~/.config/other", "reason": "outside scratch"},
            cwd="/tmp",
            env=worker_env,
            now=403.0,
        )
        body_default = Room.over(store).message_by_key("delete-guard:ses_worker:call_direct_default")["data"]["body"]
        assert "`oc.sh backup decide --action delete --by-role ROLE --by-ref REF --reason-file F --apply PATH`" in body_default
        assert "`oc.sh room answer M-<n> --file F`" in body_default
    finally:
        store.close()
