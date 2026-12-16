"""Unit 5 5b tests for NEW scripts/oc_promote.py (U5-P5, I-11 programs.promote)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from engine.state import schema as state_schema
from engine.store import Store
import oc_promote


PROG = "[ap:PRG001]"


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    return store


def _seed_program(
    store: Store,
    pid: str = PROG,
    *,
    kind: str | None = "quick",
    title: str | None = "Original Title",
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, ?, ?, 100.0, 'ses_init', '[]',
                NULL, NULL, NULL, NULL, NULL, NULL,
                'open', NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, kind, title),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    seat: str | None = None,
    holds_seat: int = 0,
    program: str | None = PROG,
    engine: str = "opencode",
    generation: int | None = None,
    binding_secret: str | None = None,
) -> dict[str, str]:
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest() if binding_secret else None
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, ?, '[ap:SOCK01]', NULL, 'conductor',
                NULL, NULL, NULL, NULL,
                ?, NULL, NULL, ?, ?,
                NULL, NULL, ?, 1, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, 'program', NULL, ?, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (
                sid,
                engine,
                program,
                generation,
                "boot-1" if engine != "opencode" else None,
                binding_sha,
                seat,
                holds_seat,
                "/tmp/run" if engine != "opencode" else None,
            ),
        )
    if engine == "opencode":
        return {"OPENCODE_SESSION_ID": sid}
    if engine == "claude":
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(generation),
            "CC_CONTEXT_BINDING": binding_secret or "",
        }
    return {
        "AGY_CONTEXT_EXECUTION_ID": sid,
        "AGY_CONTEXT_GENERATION": str(generation),
        "AGY_CONTEXT_BINDING": binding_secret or "",
    }


def test_cas_quick_to_full_hold_in_transaction(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick", title="Quick Work")
        env = _seed_session(store, "ses_lead1", seat=f"program:{PROG}", holds_seat=1)

        rc = oc_promote.main([PROG, "--json"], store=store, env=env)
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload == {"ok": True, "program": PROG, "promoted": True}

        row = store.read("SELECT kind, title FROM programs WHERE id = ?", (PROG,))[0]
        assert row["kind"] == "full"
        assert row["title"] == "Quick Work"

        # Invalid bare-core handle refused as invalid_argument (no bare-core coercion).
        rc_bad = oc_promote.main(["PRG001", "--json"], store=store, env=env)
        assert rc_bad == 1
        err_payload = json.loads(capsys.readouterr().out)
        assert err_payload["ok"] is False
        assert err_payload["error"]["code"] == "invalid_argument"

        # Retired/forbidden flags rejected by argparse as usage errors.
        for bad_flag in ("--decision", "--state", "--by"):
            with pytest.raises(SystemExit) as exc:
                oc_promote.parser().parse_args([PROG, bad_flag, "x"])
            assert exc.value.code == 2
    finally:
        store.close()


def test_title_written_in_the_promotion(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick", title="Old Quick Title")
        env = _seed_session(store, "ses_lead2", seat=f"program:{PROG}", holds_seat=1)

        rc = oc_promote.main([PROG, "--title", "Promoted Full Title", "--json"], store=store, env=env)
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload == {"ok": True, "program": PROG, "promoted": True}

        row = store.read("SELECT kind, title FROM programs WHERE id = ?", (PROG,))[0]
        assert row["kind"] == "full"
        assert row["title"] == "Promoted Full Title"
    finally:
        store.close()


def test_already_full_returns_false(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="full", title="Already Full")
        env = _seed_session(store, "ses_lead3", seat=f"program:{PROG}", holds_seat=1)

        rc = oc_promote.main([PROG, "--title", "Ignored Title", "--json"], store=store, env=env)
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload == {"ok": True, "program": PROG, "promoted": False}

        row = store.read("SELECT kind, title FROM programs WHERE id = ?", (PROG,))[0]
        assert row["kind"] == "full"
        assert row["title"] == "Already Full"
    finally:
        store.close()


def test_not_recorded_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind=None, title="Null Kind")
        env = _seed_session(store, "ses_lead4", seat=f"program:{PROG}", holds_seat=1)

        rc = oc_promote.main([PROG, "--json"], store=store, env=env)
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "not_recorded"
        assert "program-meta set" in payload["error"]["message"]

        row = store.read("SELECT kind FROM programs WHERE id = ?", (PROG,))[0]
        assert row["kind"] is None

        # Absent program surfaces core not_found verbatim (CQ-U5-4).
        missing = "[ap:NOPE99]"
        env_other = _seed_session(store, "ses_lead5", seat=f"program:{missing}", holds_seat=1, program=missing)
        rc_missing = oc_promote.main([missing, "--json"], store=store, env=env_other)
        assert rc_missing == 1
        missing_payload = json.loads(capsys.readouterr().out)
        assert missing_payload["error"]["code"] == "not_found"
    finally:
        store.close()


def test_non_holder_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, kind="quick", title="Protected Quick")
        env_primary = _seed_session(store, "ses_mgr", seat="role:primary", holds_seat=1, program=None)

        rc = oc_promote.main([PROG, "--json"], store=store, env=env_primary)
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "no_authority"

        row = store.read("SELECT kind FROM programs WHERE id = ?", (PROG,))[0]
        assert row["kind"] == "quick"

        # Missing identity refused loudly as no_identity before opening write tx.
        rc_anon = oc_promote.main([PROG, "--json"], store=store, env={})
        assert rc_anon == 1
        anon_payload = json.loads(capsys.readouterr().out)
        assert anon_payload["error"]["code"] == "no_identity"
    finally:
        store.close()
