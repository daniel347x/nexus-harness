"""Unit 7 checkpoint 7i-c tests for U7-P11 rebuilt oc_dev_artifacts over dev_roots (Design §3.9.10)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from engine.dev_roots import schema as dev_roots_schema
from engine.mark import schema as mark_schema
from engine.state import schema as state_schema
from engine.store import Store
import oc_dev_artifacts as D


def _seed_cli_store(eng_dir: Path) -> None:
    store = Store.open(eng_dir / "engine.sqlite3", create=True)
    try:
        state_schema.ensure(store)
        mark_schema.ensure(store)
        dev_roots_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO programs (
                    id, kind, title, started_at, started_by, excluded_families,
                    paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                    lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                    notes_ap, skyview, brief, project_map
                ) VALUES (
                    '[ap:PROG01]', 'full', 'Demo', 100.0, 'ses_cli', NULL,
                    NULL, NULL, NULL, NULL, NULL, NULL,
                    'sealed', 101.0, 'ses_cli', NULL, NULL,
                    NULL, NULL, NULL, NULL
                )"""
            )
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
                    'ses_cli', 'opencode', '[ap:PROG01]', NULL, NULL, 'worker',
                    'm', NULL, NULL, NULL,
                    NULL, NULL, NULL, NULL, NULL,
                    NULL, NULL, NULL, NULL, 0, NULL,
                    0, NULL, NULL,
                    NULL, NULL, NULL,
                    100.0, NULL, NULL, NULL,
                    NULL, 'program', NULL, NULL, NULL,
                    NULL, 0, NULL, NULL, NULL
                )"""
            )
    finally:
        store.close()


def test_dev_artifacts_cli_add_list_clean_over_isolated_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    eng_dir = tmp_path / "eng"
    eng_dir.mkdir()
    _seed_cli_store(eng_dir)

    repos_root = tmp_path / "repos"
    scratch_root = repos_root / "oc-scratch"
    victim = scratch_root / "scratch-root"
    victim.mkdir(parents=True)
    (victim / "keep.txt").write_text("temp", encoding="utf-8")
    fake_proc = tmp_path / "fake-proc"
    fake_proc.mkdir()

    monkeypatch.setenv("OC_ENGINE_DIR", str(eng_dir))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_cli")
    monkeypatch.setattr(D, "_default_repos_root", lambda: os.path.realpath(repos_root))
    monkeypatch.setattr(D, "_default_scratch_root", lambda: os.path.realpath(scratch_root))
    real_proc = D.check_proc_in_use
    monkeypatch.setattr(D, "check_proc_in_use", lambda rp, **kw: real_proc(rp, proc_root=fake_proc, self_pid=9999))

    assert D.main(["add", "--program", "[ap:PROG01]", "--kind", "scratch", "--path", str(victim)]) == 0
    out_add = json.loads(capsys.readouterr().out)
    assert out_add["ok"] is True
    assert out_add["state"] == "active"
    assert out_add["root_path"] == os.path.realpath(victim)

    assert D.main(["list", "--program", "[ap:PROG01]"]) == 0
    out_list = json.loads(capsys.readouterr().out)
    assert len(out_list["items"]) == 1
    assert out_list["items"][0]["root_path"] == os.path.realpath(victim)

    # Dry run keeps directory on disk.
    assert D.main(["clean", "[ap:PROG01]"]) == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert out_dry["apply"] is False
    assert len(out_dry["would_remove"]) == 1
    assert out_dry["proc_unreadable"] == 0
    assert victim.exists()

    # Apply removes scratch directory and updates dev_roots state='removed'.
    assert D.main(["clean", "[ap:PROG01]", "--apply"]) == 0
    out_apply = json.loads(capsys.readouterr().out)
    assert out_apply["apply"] is True
    assert len(out_apply["removed"]) == 1
    assert out_apply["proc_unreadable"] == 0
    assert not victim.exists()


def test_no_pending_stub_or_legacy_prose_body_remains() -> None:
    for removed in (
        "PENDING_CODE",
        "PENDING_MESSAGE",
        "DevRootsPendingError",
        "LIST_NAME",
        "REPOS_ROOT",
        "development_list",
        "listed_roots",
        "release_status",
        "live_directories",
        "clone_evidence",
        "check_clone",
        "cleanup_program",
        "account_text",
        "remove_root",
        "worktrees_in",
        "repositories_in",
        "disk_path",
        "path_key",
        "local_path",
        "git",
    ):
        assert not hasattr(D, removed), f"oc_dev_artifacts must not keep retired symbol {removed}"

    source = Path(D.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "dev_roots_pending_design_rev",
        "DevRootsPendingError",
        "record_kind",
        "timeout=",
        "time.sleep",
        "date.fromisoformat",
        "project_maps_location",
        "oc_seal_status",
        "oc_seal_ledger",
        "oc_claude",
        "Development artifacts",
    ):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in oc_dev_artifacts.py"
