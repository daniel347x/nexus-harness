"""Unit 9 9c mechanical & behavioral tests: zero unapproved CLI/utility deadlines, caches, swallows, or --headless=false."""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import subprocess

import pytest

SCRIPTS = Path(__file__).resolve().parent


def test_headless_chrome_refuses_non_headless_flag_and_has_no_timeout_or_sleep_loop():
    script = SCRIPTS / "headless_chrome.sh"
    src = script.read_text(encoding="utf-8")
    assert "OC_CHROME_TIMEOUT" not in src
    assert "timeout --kill-after" not in src
    assert "sleep 0.1" not in src
    done = subprocess.run(
        ["bash", str(script), "--headless=false", "about:blank"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2
    assert "refusing --headless=false" in done.stderr


def test_oc_workflowy_tab_has_no_deadline_or_poll_loop(monkeypatch):
    import oc_workflowy_tab as tab

    assert not hasattr(tab, "TabClient")
    src = Path(tab.__file__).read_text(encoding="utf-8")
    assert "settimeout" not in src
    assert "asyncio.sleep" not in src
    assert "wait_seconds" not in src

    profile = tab.Profile(root=Path("/tmp"), directory="Profile 1", name="Dan", email="dan@example.com")
    statuses = [
        {"endpoints": [], "browser_connections": [{"connection_id": "c1", "ws_open": True, "endpoint_count": 0}]},
        {"endpoints": [], "browser_connections": [{"connection_id": "c1", "ws_open": True, "endpoint_count": 0}]},
        {"endpoints": [{"connection_id": "c1"}], "browser_connections": [{"connection_id": "c1", "ws_open": True, "endpoint_count": 1}]},
    ]
    opened: list[tuple[str, str]] = []

    async def fake_status(_wf):
        return statuses.pop(0)

    monkeypatch.setattr(tab, "broker_status", fake_status)
    monkeypatch.setattr(tab, "chrome_roots", lambda: [])
    monkeypatch.setattr(tab, "resolve_profile", lambda _roots: profile)
    monkeypatch.setattr(tab, "open_tab", lambda prof, url: opened.append((prof.directory, url)))

    out = asyncio.run(tab.recover(object()))
    assert opened == [("Profile 1", tab.WORKFLOWY_URL)]
    assert "broker endpoint registered" in out


def test_nexus_vocab_reads_without_mtime_cache(tmp_path):
    import nexus_vocab as nv

    src = Path(nv.__file__).read_text(encoding="utf-8")
    assert "st_mtime" not in src
    assert "_cache" not in src

    cfg = tmp_path / "vocab.toml"
    cfg.write_text(
        'schema_version = 1\nsource = "test"\n[dock]\nanchor_dock_tags = ["#wfy-ns"]\n'
        'local_dock_postfixes = ["local"]\nfavorite_dock_postfixes = ["fav"]\ndeprecated_dock_postfixes = ["deprecated"]\n',
        encoding="utf-8",
    )
    v1 = nv.load_dock_vocabulary(path=cfg)
    assert v1.bases == ("wfy-ns",)
    cfg.write_text(
        'schema_version = 1\nsource = "test"\n[dock]\nanchor_dock_tags = ["#wfy-ns", "#wfy-alt"]\n'
        'local_dock_postfixes = ["local"]\nfavorite_dock_postfixes = ["fav"]\ndeprecated_dock_postfixes = ["deprecated"]\n',
        encoding="utf-8",
    )
    v2 = nv.load_dock_vocabulary(path=cfg)
    assert v2.bases == ("wfy-ns", "wfy-alt")


def test_oc_measure_drops_cache_and_proxy_ttl_and_surfaces_malformed_json():
    import oc_measure as m

    assert not hasattr(m, "CACHE_PATH")
    assert not hasattr(m, "CACHE_TTL_S")
    assert not hasattr(m, "PROXY_TTL")
    with pytest.raises(ValueError, match="malformed render_symbols JSON"):
        m.map_roots([("render", "lightning_rod render_symbols {not-json")])
    with pytest.raises(ValueError, match="malformed render_symbols JSON"):
        m.mapped_symbols([("render", "lightning_rod render_symbols {not-json")])


def test_oc_shelves_imports_cleanly_without_oc_common_and_fixes_beacon():
    import oc_shelves as sh

    assert len(sh.SHELVES) >= 1
    assert sh.clean_name("[name: not editable] Hello") == "Hello"
    src = Path(sh.__file__).read_text(encoding="utf-8")
    assert "\n# @beacon[\n#   id=oc_shelves@main," in src


def test_c3a_utilities_have_no_unapproved_timeouts_or_sleeps():
    checked = [
        "workflowy_endpoint.py",
        "oc_vitals.py",
        "oc_measure.py",
        "oc_pocock.py",
        "oc_workflowy_tab.py",
        "oc_qrun.py",
        "oc_shelves.py",
        "oc_stream_status.py",
        "oc_feature_smoke.py",
        "nexus_vocab.py",
        "oc_export_relocate.py",
    ]
    forbidden = re.compile(r"timeout\s*=|time\.sleep|asyncio\.sleep|settimeout\(|run_bounded|contextlib\.suppress\(Exception\)")
    for name in checked:
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        hits = [f"{name}:{i}: {line}" for i, line in enumerate(src.splitlines(), 1) if forbidden.search(line)]
        assert hits == [], f"Unexpected timeout/sleep/suppress hits: {hits}"


def test_export_excludes_nested_opted_out_program_and_matches_ap_and_uuid_domains(tmp_path):
    """U9H-4 & U9I-1: Room programs match strictly by AP core and Settings.docks by UUID; nested opt-out stops walk."""
    import oc_export as E
    import oc_export_layout as L
    from oc_export_git import Repo
    from test_oc_export_no_record_kind_or_journal import FakeRoom, FakeSource, _uid

    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(1), "[ap:OUTER1] PROGRAM · Outer", parent=_uid(0))
    src.add(_uid(2), "[ap:CHAP01] Chapter holding nested units", parent=_uid(1), note="chapter intro")
    src.add(_uid(3), "[ap:OPTOUT] PROGRAM · Secret Opt-Out", parent=_uid(2), note="SECRET_OPT_OUT_TEXT")
    src.add(_uid(4), "[ap:SECRET] Child of opted-out", parent=_uid(3), note="NESTED_SECRET_CHILD")
    src.add(_uid(5), "[ap:DOCK99] 📚 Opted-In Dock #wfy-ns", parent=_uid(2), note="SEPARATE_DOCK_TEXT")
    src.add(_uid(6), "[ap:DKPAGE] Page in Dock", parent=_uid(5), note="SEPARATE_DOCK_CHILD")
    src.add(_uid(7), "[ap:KEEP01] Sibling kept", parent=_uid(2), note="KEPT_SIBLING_TEXT")

    room = FakeRoom()
    room.add_program("OUTER1", kind="full", export_opt_out=False)
    room.add_program("OPTOUT", kind="full", export_opt_out=True)
    settings = E.Settings(repository=repo.path, cap=400000, configured=True,
                          docks=[{"core": "DOCK99", "root_id": _uid(5)}])
    ex = E.Exporter(repo, src, settings, room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)

    # exportable_units selects OUTER1 + DOCK99 (never OPTOUT)
    selected = ex.exportable_units()
    assert [(u.kind, u.core) for u in selected] == [("program", "OUTER1"), ("dock", "DOCK99")]
    # RootBoundaries includes BOTH OUTER1 and OPTOUT by AP core, and DOCK99 by UUID
    bounds = ex.root_boundaries()
    assert bounds.program_cores == frozenset({"OUTER1", "OPTOUT"})
    assert bounds.dock_uuids == frozenset({_uid(5)})

    # OUTER1 must switch to chapters (never PROGRAM.md book) and exclude OPTOUT and DOCK99 completely
    out = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "OUTER1"), reason="boundary check"))
    assert out.error is None and out.commits == 1
    files = repo.ls_files(out.folder)
    assert f"{out.folder}/PROGRAM.md" not in files
    assert f"{out.folder}/README.md" in files
    all_text = "\n".join(repo.show(f) or "" for f in files)
    assert "KEPT_SIBLING_TEXT" in all_text
    assert "SECRET_OPT_OUT_TEXT" not in all_text
    assert "NESTED_SECRET_CHILD" not in all_text
    assert "SEPARATE_DOCK_TEXT" not in all_text
    assert "SEPARATE_DOCK_CHILD" not in all_text

    # Innermost-first opt-out stop: units_for & folder_for inside OPTOUT NEVER walk up to OUTER1
    assert asyncio.run(ex.units_for(_uid(4))) == []
    report_dir = asyncio.run(ex.folder_for(_uid(4)))
    assert report_dir.relative_to(repo.path).as_posix().startswith("reports/")
    assert "OUTER1" not in str(report_dir)
    # Inside DOCK99 selects DOCK99 by UUID domain
    dock_units = asyncio.run(ex.units_for(_uid(6)))
    assert [(u.kind, u.root_id, u.core) for u in dock_units] == [("dock", _uid(5), "DOCK99")]


def test_export_excludes_20_nested_boundaries_inside_ordinary_chapter_render_unbounded_and_fails_closed(
    tmp_path, monkeypatch
):
    """U9J-2 & U9K-3: 20+ nested boundaries at multiple depths render with zero cap, clamped headings, and fail closed."""
    import oc_export as E
    import oc_export_layout as L
    from oc_export_git import Repo
    from test_oc_export_no_record_kind_or_journal import FakeRoom, FakeSource, _uid

    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    src = FakeSource()
    src.add(_uid(0), "Root")
    src.add(_uid(1), "[ap:BIG001] PROGRAM · Big Outer", parent=_uid(0))
    src.add(_uid(2), "[ap:CHAP01] Chapter Root", parent=_uid(1),
            note="Intro\n```python\n# code comment stays h1\n```")
    src.add(_uid(3), "[ap:DEEP01] Split Ancestor", parent=_uid(2), note="Split note")
    src.add(_uid(4), "[ap:CLEAN1] Clean Deep Child", parent=_uid(3), note="##### Five\n###### Six\nClean deep body")

    room = FakeRoom()
    room.add_program("BIG001", kind="full", export_opt_out=False)
    docks: list[dict[str, str]] = []
    # Add 15 nested opted-out programs + 7 nested opted-in Docks = 22 nested boundaries (> 16 MAX_LENS_ATOMS!)
    for i in range(15):
        core = f"OPT{i:03d}"
        parent = _uid(2) if i % 2 == 0 else _uid(3)
        nid = _uid(100 + i)
        src.add(nid, f"[ap:{core}] PROGRAM · OptOut {i}", parent=parent, note=f"LEAK_PROG_{i}")
        room.add_program(core, kind="full", export_opt_out=True)
    for j in range(7):
        core = f"DCK{j:03d}"
        parent = _uid(2) if j % 2 == 0 else _uid(3)
        nid = _uid(200 + j)
        src.add(nid, f"[ap:{core}] 📚 Dock {j} #wfy-ns", parent=parent, note=f"LEAK_DOCK_{j}")
        docks.append({"core": core, "root_id": nid})

    settings = E.Settings(repository=repo.path, cap=400000, configured=True, docks=docks)
    ex = E.Exporter(repo, src, settings, room=room, cut_ledger_path=tmp_path / "cuts.jsonl", log=lambda *_: None)

    out = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "BIG001"), reason="22 boundaries"))
    assert out.error is None and out.commits == 1
    chap_file = next(f for f in repo.ls_files(out.folder) if "CHAP01" in f)
    chap_text = (repo.path / chap_file).read_text(encoding="utf-8")

    # Fence-aware clamped heading shift: fenced `# code comment stays h1` untouched; `##### Five` clamped to `######`
    assert "# code comment stays h1" in chap_text
    assert "## [ap:DEEP01] Split Ancestor" in chap_text
    assert "### [ap:CLEAN1] Clean Deep Child" in chap_text
    assert "###### Five" in chap_text and "###### Six" in chap_text
    assert "Clean deep body" in chap_text
    for i in range(15):
        assert f"LEAK_PROG_{i}" not in chap_text
    for j in range(7):
        assert f"LEAK_DOCK_{j}" not in chap_text

    # Fail-closed: render error on any segment aborts prepare_unit before apply_unit (no fallback to raw render!)
    before_head = repo.head()
    real_render = src.render

    async def fail_clean_child(node_id, *, alone=False):
        if node_id == _uid(4):
            raise E.ExportFailed("segment render error", code="glimpse_failed")
        return await real_render(node_id, alone=alone)

    monkeypatch.setattr(src, "render", fail_clean_child)
    failed = asyncio.run(ex.export_unit(E.Unit("program", _uid(1), "BIG001"), reason="fail closed"))
    assert failed.error is not None and "segment render error" in failed.error
    assert failed.commits == 0 and repo.head() == before_head


def test_export_write_status_failure_raises_loudly_and_cmd_status_names_corrupt_json(tmp_path, monkeypatch, capsys):
    """Veto [ap:OZQN5X] Fail 5: write_status failure raises loudly in cmd_run; corrupt status.json named in cmd_status."""
    from types import SimpleNamespace
    import oc_export as E
    from oc_export_git import Repo

    repo = Repo(tmp_path / "nexus-data")
    repo.init()
    settings_file = tmp_path / "export.json"
    E.save_settings(E.Settings(repository=repo.path, configured=True), settings_file)

    async def ok_with_source(repo_arg, settings_arg, body, **_kw):
        return []

    monkeypatch.setattr(E, "with_source", ok_with_source)
    bad_status_dir = tmp_path / "status-is-a-directory"
    bad_status_dir.mkdir()
    with pytest.raises(OSError):
        E.cmd_run(
            SimpleNamespace(sweep=False),
            settings_file=settings_file,
            status_file=bad_status_dir,
            memory_state_dir=tmp_path / "mem",
        )

    corrupt_status = tmp_path / "status.json"
    corrupt_status.write_text("{corrupt", encoding="utf-8")
    rc = E.cmd_status(SimpleNamespace(json=True), settings_file=settings_file, status_file=corrupt_status)
    captured = capsys.readouterr()
    assert rc == 1
    assert f"status_unreadable: {corrupt_status}" in captured.err
    payload = __import__("json").loads(captured.out)
    assert payload["status_error"].startswith(f"status_unreadable: {corrupt_status}:")


def test_export_pipeline_has_no_unapproved_timeouts_sleeps_or_swallows():
    checked = [
        "oc_export.py",
        "oc_export_git.py",
        "oc_export_layout.py",
        "oc_export_manifest.py",
        "oc_export_relocate.py",
    ]
    forbidden = re.compile(
        r"timeout\s*=|time\.sleep|asyncio\.sleep|settimeout\(|run_bounded|contextlib\.suppress\(Exception\)"
        r"|wait_s\s*=|DOUBLE_RETIRED_RETRY_S|BULK_YIELD_POLL_S|NOW_LOCK_WAIT|_run_lock_async"
        r"|infer_record_kind|record_kinds|JOURNAL_NAME|Journal-Through|latest_export_message"
        r"|OPT_OUT_TAG|DOCK_TAG|is_unit_root|is_program_root|backfill_from_git|oc_usage_wake|proc_witness"
        r'|OC_EXPORT_SETTINGS|OC_EXPORT_STATUS|OC_EXPORT_RENDER_DIR|OC_MEMORY_STATE_DIR|"record_kind"|record_kind\s*='
    )
    for name in checked:
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        hits = [f"{name}:{i}: {line}" for i, line in enumerate(src.splitlines(), 1) if forbidden.search(line)]
        assert hits == [], f"Unexpected forbidden hits in {name}: {hits}"
