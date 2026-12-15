"""Unit 7 checkpoint 7e tests for U7-P11 rebuilt oc_dev_artifacts."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import oc_dev_artifacts as D


def test_verbs_refuse_dev_roots_pending_design_rev(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    victim = tmp_path / "scratch-root"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("still here", encoding="utf-8")

    with pytest.raises(D.DevRootsPendingError) as err_add:
        D.add("[ap:PROG01]", str(victim), kind="scratch", apply=True)
    assert err_add.value.code == "dev_roots_pending_design_rev"

    with pytest.raises(D.DevRootsPendingError) as err_clean_prog:
        D.clean("[ap:PROG01]", apply=True)
    assert err_clean_prog.value.code == "dev_roots_pending_design_rev"

    with pytest.raises(D.DevRootsPendingError) as err_clean_path:
        D.clean(path=str(victim), apply=True)
    assert err_clean_path.value.code == "dev_roots_pending_design_rev"

    rc_add = D.main(["add", "[ap:PROG01]", str(victim), "--apply"])
    assert rc_add == 1
    out_add = json.loads(capsys.readouterr().err)
    assert out_add["ok"] is False
    assert out_add["code"] == "dev_roots_pending_design_rev"
    assert out_add["verb"] == "add"

    rc_clean = D.main(["clean", "[ap:PROG01]", "--apply"])
    assert rc_clean == 1
    out_clean = json.loads(capsys.readouterr().err)
    assert out_clean["ok"] is False
    assert out_clean["code"] == "dev_roots_pending_design_rev"
    assert out_clean["verb"] == "clean"

    rc_clean_path = D.main(["clean", "--path", str(victim), "--apply"])
    assert rc_clean_path == 1
    out_path = json.loads(capsys.readouterr().err)
    assert out_path["ok"] is False
    assert out_path["code"] == "dev_roots_pending_design_rev"

    # Nothing on disk was touched or removed.
    assert victim.exists()
    assert marker.read_text(encoding="utf-8") == "still here"


def test_no_prose_title_or_calendar_body_remains() -> None:
    for removed in (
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
        assert not hasattr(D, removed), f"oc_dev_artifacts must not keep vetoed symbol {removed}"

    source = Path(D.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "timeout=",
        "shutil.rmtree",
        "subprocess",
        "date.fromisoformat",
        "project_maps_location",
        "oc_seal_status",
        "oc_seal_ledger",
        "oc_claude",
        "Development artifacts",
    ):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in oc_dev_artifacts.py"
