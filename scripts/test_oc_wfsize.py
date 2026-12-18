"""Targeted Destination 2 tests for scripts/oc_wfsize.py and scripts/systemd/oc-wfsize.{service,timer}.

Runs strictly on isolated tmp_path stores, synthetic NEXUS runtimes, and real Room/Store instances;
touches zero live stores or daemons.
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from engine.dev_roots import schema as dev_roots_schema
from engine.mark import schema as mark_schema
from engine.relay import schema as relay_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_wfsize as size

NOW = datetime(2026, 12, 15, 19, 15, 0, tzinfo=timezone.utc)
REPO_ROOT = Path(__file__).resolve().parent.parent


def _open_isolated_store(tmp_path: Path, *, with_relay_schema: bool = False) -> tuple[Store, Path]:
    store_dir = tmp_path / "engine-store"
    store_dir.mkdir(parents=True, exist_ok=True)
    store = Store.open(store_dir / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    dev_roots_schema.ensure(store)
    if with_relay_schema:
        relay_schema.ensure(store)
    return store, store_dir


def _seed_program(
    store: Store,
    pid: str,
    *,
    kind: str = "full",
    lifecycle: str = "open",
    sealed_at: float | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, ?, 'Demo', 100.0, 'ses_primary', NULL,
                NULL, NULL, NULL, NULL, NULL, NULL,
                ?, ?, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, kind, lifecycle, sealed_at),
        )


def _seed_keep_mark(store: Store, pid: str, *, cleared_at: float | None = None) -> None:
    with store.write("mark") as tx:
        tx.execute(
            "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at, version) "
            "VALUES (?, 'keep', '', '{}', 100.0, ?, 1)",
            (f"program:{pid}", cleared_at),
        )


def _seed_dev_root(
    store: Store,
    root_path: str,
    program: str,
    *,
    kind: str = "scratch",
    repo_path: str | None = None,
    state: str = "active",
    created_by: str = "ses_worker1",
    created_at: str = "2026-12-17T10:00:00Z",
    removed_at: str | None = None,
    removed_by: str | None = None,
) -> None:
    with store.write("dev_roots") as tx:
        tx.execute(
            """INSERT INTO dev_roots (
                root_path, program, kind, repo_path, state,
                created_by, created_at, removed_at, removed_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (root_path, program, kind, repo_path, state, created_by, created_at, removed_at, removed_by),
        )


def _write_synthetic_runtime(
    tmp_path: Path,
    nodes: list[dict[str, Any]],
    *,
    epoch: int = 1,
    snapshot_ts: str = "2026-12-15T19:00:00Z",
    name: str = "wf-runtime",
) -> Path:
    runtime = tmp_path / name
    account = runtime / "cartographer_jobs" / ".coherence" / ("a" * 32)
    account.mkdir(parents=True, exist_ok=True)
    snap_path = runtime / "nodes_export_cache" / f"20261215-190000-000000_pid1_e{epoch}_nodes_export_snapshot.json"
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text(
        json.dumps(
            {
                "snapshot_schema_version": 1,
                "epoch_number": epoch,
                "snapshot_timestamp": snapshot_ts,
                "nodes_export": {"nodes": nodes},
            }
        ),
        encoding="utf-8",
    )
    (account / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "base_snapshot_path": str(snap_path),
                "epoch_number": epoch,
                "updated_at": snapshot_ts,
            }
        ),
        encoding="utf-8",
    )
    return runtime


class FakeRoom:
    def __init__(self, programs, *, error=None):
        self._programs = programs
        self._error = error

    def programs(self, *, include_sealed=False, live=True, limit=100, cursor=None):
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True, "items": list(self._programs), "has_more": False, "next_cursor": None}

    def program_kind(self, handle):
        for p in self._programs:
            if p["id"] == handle:
                if p.get("kind") is None:
                    return {"ok": False, "error": {"code": "not_recorded", "message": "kind not recorded"}}
                return {"ok": True, "data": {"program": handle, "kind": p["kind"]}}
        return {"ok": False, "error": {"code": "no_program", "message": "missing"}}


def _nodes():
    return [
        {"id": "root-ms", "name": "Manager Sessions", "note": "", "parent_id": None},
        # Tagged #prog-root in title, NOT in Room: MUST NOT be classified as a program!
        {"id": "fake-tag", "name": "[ap:FAKE01] Untagged in Room #prog-root", "note": "x" * 500, "parent_id": "root-ms"},
        # Registered in Room WITHOUT any #prog-root tag in title: MUST be classified as a program!
        {"id": "prog-a", "name": "[ap:PROGA1] Real Program A", "note": "a" * 100, "parent_id": "root-ms"},
        {"id": "child-a", "name": "Child of A", "note": "b" * 200, "parent_id": "prog-a"},
        # Nested Room program inside A: counted once under B, not double-counted under A.
        {"id": "prog-b", "name": "[ap:PROGB2] Nested Program B", "note": "c" * 300, "parent_id": "prog-a"},
    ]


def test_measure_records_uses_room_programs_only_no_prog_root_scrape():
    room = FakeRoom(
        [
            {"id": "[ap:PROGA1]", "kind": "full", "lifecycle": "open", "paused_until": None, "shows": "running"},
            {"id": "[ap:PROGB2]", "kind": None, "lifecycle": "sealed", "paused_until": None, "shows": "sealed"},
        ]
    )
    measured = size.measure_records(_nodes(), room=room)
    assert set(measured["programs"].keys()) == {"prog-a", "prog-b"}
    assert "fake-tag" not in measured["programs"]
    assert measured["programs"]["prog-a"]["room_facts"]["kind"] == "full"
    assert measured["programs"]["prog-b"]["room_facts"]["kind"] == "not recorded"
    assert measured["programs"]["prog-b"]["room_facts"]["lifecycle"] == "sealed"
    # Nested program B is not double-counted inside A.
    assert measured["programs"]["prog-a"]["nodes"] == 2
    assert measured["programs"]["prog-b"]["nodes"] == 1
    assert measured["identities"]["fake-tag"]["program"] is None


def test_measure_records_raises_visibly_on_room_error():
    room = FakeRoom([], error={"code": "store_unreadable", "message": "db locked"})
    with pytest.raises(RuntimeError, match="Room.programs failed"):
        size.measure_records(_nodes(), room=room)


def test_prune_keeps_thirty_calendar_nights_by_filename(tmp_path):
    for ago in range(40):
        day = (NOW - timedelta(days=ago)).date().isoformat()
        size.write_json(tmp_path / "nights" / f"{day}.json.gz", {"nodes": {}})
        size.write_json(tmp_path / "reports" / f"{day}.json", {})
    removed = size.prune(tmp_path, NOW.date())
    assert len(removed) == 20
    assert len(list((tmp_path / "nights").glob("*"))) == 30
    assert len(list((tmp_path / "reports").glob("*"))) == 30


def test_status_absent_vs_corrupt_fails_visibly(tmp_path):
    absent = size.status(tmp_path, NOW)
    assert "not measured yet" in absent["line"]

    (tmp_path / "status.json").write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="wfsize_status_unreadable"):
        size.status(tmp_path, NOW)

    size.write_json(tmp_path / "status.json", {"line": "Workflowy: 10.0 MB", "checked_at": size.stamp(NOW)})
    ok = size.status(tmp_path, NOW)
    assert ok["line"] == "Workflowy: 10.0 MB"
    overdue = size.status(tmp_path, NOW + timedelta(days=3))
    assert "overdue" in overdue["line"]


def test_run_nightly_sends_act2_notice_and_returns_nonzero_on_failure(tmp_path, monkeypatch):
    sent = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"ok": True}

    store, store_dir = _open_isolated_store(tmp_path, with_relay_schema=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(store_dir))
    try:
        _seed_program(store, "[ap:PROGA1]", kind="full", lifecycle="open")
        room = Room.over(store)
        wf_dir = tmp_path / "wfsize"
        base = {
            **size.measure_records(_nodes(), room=room),
            "snapshot_timestamp": size.stamp(NOW),
            "epoch_number": 1,
            "snapshot_path": "/synthetic/snap1.json",
            "cache_file_bytes": 1000,
            "manifest_updated_at": size.stamp(NOW),
        }
        monkeypatch.setattr(size, "measure", lambda runtime=None, room=None: base)
        assert size.run_nightly(wf_dir, NOW, room=room, send_fn=fake_send) == 0
        assert sent == []
        # Borrowed Room remains open after run_nightly.
        assert room.programs(include_sealed=True, live=False)["ok"] is True

        # Second night with a >100 KiB new node triggers an act-2 notice to role:inbox.
        grown_nodes = _nodes() + [{"id": "big-1", "name": "Big Page", "note": "z" * 200_000, "parent_id": "prog-a"}]
        day2 = {
            **size.measure_records(grown_nodes, room=room),
            "snapshot_timestamp": size.stamp(NOW + timedelta(days=1)),
            "epoch_number": 2,
            "snapshot_path": "/synthetic/snap2.json",
            "cache_file_bytes": 205_000,
            "manifest_updated_at": size.stamp(NOW + timedelta(days=1)),
        }
        monkeypatch.setattr(size, "measure", lambda runtime=None, room=None: day2)
        assert size.run_nightly(wf_dir, NOW + timedelta(days=1), room=room, send_fn=fake_send) == 0
        assert len(sent) == 1
        assert sent[0]["kind"] == "notice"
        assert sent[0]["to"] == "role:inbox"
        assert sent[0]["attested_actor"] is True
        assert sent[0]["act"] == "notice"

        # Measurement failure records error, notifies once, and exits non-zero (1) so ExecStopPost= fires.
        def boom(*a, **kw):
            raise RuntimeError("cache unreadable")

        monkeypatch.setattr(size, "measure", boom)
        assert size.run_nightly(wf_dir, NOW + timedelta(days=2), room=room, send_fn=fake_send) == 1
        assert len(sent) == 2
        assert "cache unreadable" in size.status(wf_dir, NOW + timedelta(days=2))["line"]
        assert room.programs(include_sealed=True, live=False)["ok"] is True
    finally:
        store.close()


def test_systemd_oc_wfsize_units_follow_hung_run_rule():
    svc = (REPO_ROOT / "scripts/systemd/oc-wfsize.service").read_text(encoding="utf-8")
    tmr = (REPO_ROOT / "scripts/systemd/oc-wfsize.timer").read_text(encoding="utf-8")
    assert "User=@USER@" in svc
    assert "Group=@USER@" in svc
    assert 'ExecStart=/bin/bash "@OC_SH@" wfsize --scheduled' in svc
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc
    assert "TimeoutStartSec=3600" in svc
    for bad in ("/usr/bin/timeout", "ExecStart=-", "|| true", "TimeoutStartSec=0", "RuntimeMaxSec="):
        assert bad not in svc
    assert "OnCalendar=" in tmr
    assert "WantedBy=timers.target" in tmr


def test_default_runtime_resolution_uses_workflowy_endpoint_state_dir_without_token_reads(tmp_path, monkeypatch):
    """Default oc_wfsize.measure() resolves daemon runtime via workflowy_endpoint.state_dir, never oc_view or tokens."""
    import json
    import nexus_adapter
    import oc_archive
    import workflowy_endpoint

    runtime = tmp_path / "wf-daemon-runtime"
    account = runtime / "cartographer_jobs" / ".coherence" / ("a" * 32)
    account.mkdir(parents=True)
    snap_path = runtime / "nodes_export_cache" / "20261217-190000-000000_pid1_nodes_export_snapshot.json"
    snap_path.parent.mkdir(parents=True)
    snap_path.write_text(
        json.dumps(
            {
                "snapshot_schema_version": 1,
                "epoch_number": 42,
                "snapshot_timestamp": "2026-12-17T19:00:00Z",
                "nodes_export": {"nodes": _nodes()},
            }
        ),
        encoding="utf-8",
    )
    (account / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "base_snapshot_path": str(snap_path),
                "epoch_number": 42,
                "updated_at": "2026-12-17T19:00:01Z",
            }
        ),
        encoding="utf-8",
    )
    token_file = runtime / "broker_token"
    token_file.write_text("must-never-be-read", encoding="utf-8")

    pointers = tmp_path / "workflowy_pointers.toml"
    pointers.write_text(f'[nexus]\nstate_dir = "{runtime}"\n', encoding="utf-8")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_POINTERS_PATH", pointers)

    orig_read_text = Path.read_text
    orig_read_bytes = Path.read_bytes

    def guard_read_text(self, *args, **kwargs):
        assert self != token_file, "runtime resolution must never read broker_token"
        return orig_read_text(self, *args, **kwargs)

    def guard_read_bytes(self, *args, **kwargs):
        assert self != token_file, "runtime resolution must never read broker_token"
        return orig_read_bytes(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guard_read_text)
    monkeypatch.setattr(Path, "read_bytes", guard_read_bytes)

    assert nexus_adapter.runtime_path() == runtime
    assert oc_archive.runtime_path() == runtime

    room = FakeRoom(
        [
            {"id": "[ap:PROGA1]", "kind": "full", "lifecycle": "open", "paused_until": None, "shows": "running"},
            {"id": "[ap:PROGB2]", "kind": "quick", "lifecycle": "sealed", "paused_until": None, "shows": "sealed"},
        ]
    )
    measured = size.measure(room=room)
    assert measured["epoch_number"] == 42
    assert measured["snapshot_path"] == str(snap_path)
    assert measured["node_count"] == len(_nodes())
    assert set(measured["programs"].keys()) == {"prog-a", "prog-b"}

    # Undeclared [nexus] state_dir fails closed instead of falling back to any heuristic.
    bad_pointers = tmp_path / "empty_pointers.toml"
    bad_pointers.write_text("[standing_agents]\n", encoding="utf-8")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_POINTERS_PATH", bad_pointers)
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError) as exc:
        size.measure(room=room)
    assert exc.value.code == "workflowy_state_dir_not_declared"


def test_dry_run_main_preserves_read_only_output_without_state_or_dev_roots(tmp_path, monkeypatch, capsys):
    """Preservation control: bare dry-run wfsize remains read-only and never reports dev_roots."""
    store, store_dir = _open_isolated_store(tmp_path)
    monkeypatch.setenv("OC_ENGINE_DIR", str(store_dir))
    try:
        _seed_program(store, "[ap:SEAL01]", kind="full", lifecycle="sealed", sealed_at=200.0)
        _seed_dev_root(store, "/tmp/scratch/seal01-dry", "[ap:SEAL01]", kind="scratch")
        nodes = [
            {"id": "root-ms", "name": "Manager Sessions", "note": "", "parent_id": None},
            {"id": "prog-s", "name": "[ap:SEAL01] Sealed Prog", "note": "x" * 120, "parent_id": "root-ms"},
        ]
        runtime = _write_synthetic_runtime(tmp_path, nodes, epoch=7)
        assert size.main(["--runtime", str(runtime), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["epoch_number"] == 7
        assert "retained_dev_roots" not in payload
        assert "relay_artifacts" not in payload
    finally:
        store.close()


def test_retired_relay_subprocess_seam_is_removed():
    """Verify worktree import and negative postconditions for deleted subprocess/relay machinery."""
    assert Path(size.__file__).resolve().parent == Path(__file__).resolve().parent
    assert not hasattr(size, "relay_artifact_lines")
    assert not hasattr(size, "LAUNCHER")
    assert not hasattr(size, "HERE")
    tree = ast.parse(Path(size.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert "subprocess" not in imported


def test_run_nightly_reports_retained_dev_roots_for_sealed_unkept_programs(tmp_path, monkeypatch):
    """Candidate §6 Test 1: real Store + Room end-to-end without masking monkeypatches."""
    sent: list[dict[str, Any]] = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"ok": True}

    # Include relay schema + isolated OC_ENGINE_DIR so old-code proof stays 100% inside tmp_path
    # and hits the real KeyError: 'errors' seam rather than touching any live store.
    store, store_dir = _open_isolated_store(tmp_path, with_relay_schema=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(store_dir))
    try:
        _seed_program(store, "[ap:OPEN01]", kind="full", lifecycle="open")
        _seed_dev_root(store, "/tmp/wt/open01", "[ap:OPEN01]", kind="worktree", repo_path="/tmp/repo")

        _seed_program(store, "[ap:KEPT01]", kind="full", lifecycle="sealed", sealed_at=200.0)
        _seed_keep_mark(store, "[ap:KEPT01]")
        _seed_dev_root(store, "/tmp/scratch/kept01", "[ap:KEPT01]", kind="scratch")

        _seed_program(store, "[ap:SEAL01]", kind="full", lifecycle="sealed", sealed_at=210.0)
        # Cleared keep mark must NOT suppress reporting.
        _seed_keep_mark(store, "[ap:SEAL01]", cleared_at=220.0)
        _seed_dev_root(
            store,
            "/tmp/scratch/seal01-relay",
            "[ap:SEAL01]",
            kind="scratch",
            created_at="2026-12-17T10:00:00Z",
        )
        _seed_dev_root(
            store,
            "/tmp/clone/seal01-clone",
            "[ap:SEAL01]",
            kind="clone",
            created_at="",
        )
        _seed_dev_root(
            store,
            "/tmp/wt/seal01-removed",
            "[ap:SEAL01]",
            kind="worktree",
            repo_path="/tmp/repo",
            state="removed",
            removed_at="2026-12-17T12:00:00Z",
            removed_by="oc-dev-artifacts",
        )

        nodes = [
            {"id": "root-ms", "name": "Manager Sessions", "note": "", "parent_id": None},
            {"id": "p-open", "name": "[ap:OPEN01] Open", "note": "a" * 50, "parent_id": "root-ms"},
            {"id": "p-kept", "name": "[ap:KEPT01] Kept", "note": "b" * 50, "parent_id": "root-ms"},
            {"id": "p-seal", "name": "[ap:SEAL01] Sealed", "note": "c" * 50, "parent_id": "root-ms"},
        ]
        runtime = _write_synthetic_runtime(tmp_path, nodes, epoch=10)
        wf_dir = tmp_path / "wfsize"
        room = Room.over(store)

        assert size.run_nightly(wf_dir, NOW, runtime=runtime, room=room, send_fn=fake_send) == 0

        report = size.read_json(wf_dir / "reports" / f"{NOW.date().isoformat()}.json")
        assert "relay_artifacts" not in report, f"unexpected relay_artifacts={report.get('relay_artifacts')!r}"
        assert report["retained_dev_roots"] == [
            "Retained dev root: /tmp/clone/seal01-clone · program [ap:SEAL01] · kind clone · active after seal",
            (
                "Retained dev root: /tmp/scratch/seal01-relay · program [ap:SEAL01] · kind scratch"
                " · active after seal · created 2026-12-17T10:00:00Z"
            ),
        ]
        assert len(sent) == 1
        notice = sent[0]
        assert notice["kind"] == "notice"
        assert notice["to"] == "role:inbox"
        assert notice["key"] == f"wfsize:report:{NOW.date().isoformat()}"
        assert notice["attested_actor"] is True
        assert notice["act"] == "notice"
        assert "/tmp/scratch/seal01-relay" in notice["body"]
        assert "/tmp/clone/seal01-clone" in notice["body"]
        assert "[ap:SEAL01]" in notice["body"]
        assert "kind scratch" in notice["body"]
        assert "[ap:OPEN01]" not in notice["body"]
        assert "[ap:KEPT01]" not in notice["body"]
        assert "/tmp/wt/seal01-removed" not in notice["body"]
        assert "KeyError" not in notice["body"]
        assert "relay_artifacts" not in notice["body"]
        assert "error" not in size.read_json(wf_dir / "status.json")
        assert room.programs(include_sealed=True, live=False)["ok"] is True
    finally:
        store.close()


def test_run_nightly_turnaround_quiet_after_cleanup_and_keep_mark(tmp_path, monkeypatch):
    """Candidate §6 Test 2 (C10): cleanup (state='removed') and keep mark both turn reporting quiet."""
    sent: list[dict[str, Any]] = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"ok": True}

    # Intentionally omit relay schema to prove zero relay dependency.
    store, store_dir = _open_isolated_store(tmp_path, with_relay_schema=False)
    monkeypatch.setenv("OC_ENGINE_DIR", str(store_dir))
    try:
        _seed_program(store, "[ap:SEAL01]", kind="full", lifecycle="sealed", sealed_at=200.0)
        _seed_dev_root(store, "/tmp/scratch/seal01-a", "[ap:SEAL01]", kind="scratch")
        _seed_program(store, "[ap:SEAL02]", kind="quick", lifecycle="sealed", sealed_at=205.0)
        _seed_dev_root(store, "/tmp/scratch/seal02-a", "[ap:SEAL02]", kind="scratch")

        room = Room.over(store)
        initial = size.retained_dev_root_lines(room=room)
        assert len(initial) == 2

        # Turnaround 1: mark SEAL01 root removed.
        with store.write("dev_roots") as tx:
            tx.execute(
                "UPDATE dev_roots SET state='removed', removed_at='2026-12-18T00:00:00Z', removed_by='oc-dev-artifacts' "
                "WHERE root_path='/tmp/scratch/seal01-a'"
            )
        after_remove = size.retained_dev_root_lines(room=room)
        assert len(after_remove) == 1
        assert "[ap:SEAL02]" in after_remove[0]

        # Turnaround 2: add active keep mark on SEAL02.
        _seed_keep_mark(store, "[ap:SEAL02]")
        assert size.retained_dev_root_lines(room=room) == []

        nodes = [
            {"id": "root-ms", "name": "Manager Sessions", "note": "", "parent_id": None},
            {"id": "p-1", "name": "[ap:SEAL01] S1", "note": "a" * 20, "parent_id": "root-ms"},
            {"id": "p-2", "name": "[ap:SEAL02] S2", "note": "b" * 20, "parent_id": "root-ms"},
        ]
        runtime = _write_synthetic_runtime(tmp_path, nodes, epoch=11)
        wf_dir = tmp_path / "wfsize"

        # Baseline run with borrowed Room: quiet, zero notices, no retained_dev_roots key.
        assert size.run_nightly(wf_dir, NOW, runtime=runtime, room=room, send_fn=fake_send) == 0
        report = size.read_json(wf_dir / "reports" / f"{NOW.date().isoformat()}.json")
        assert "retained_dev_roots" not in report
        assert "relay_artifacts" not in report
        assert sent == []

        # Second run with owned Room (room=None, opened locally via OC_ENGINE_DIR) on unchanged snapshot:
        # verifies one shared Room.open() across measure + retained_dev_root_lines and one close().
        opened_rooms: list[Room] = []
        closed_count = 0
        orig_open = Room.open

        @classmethod
        def _counting_open(cls, path=None):
            opened = orig_open(path)
            opened_rooms.append(opened)
            orig_close = opened.store.close

            def _wrapped_close():
                nonlocal closed_count
                closed_count += 1
                return orig_close()

            opened.store.close = _wrapped_close
            return opened

        monkeypatch.setattr(Room, "open", _counting_open)
        assert size.run_nightly(wf_dir, NOW + timedelta(days=1), runtime=runtime, send_fn=fake_send) == 0
        assert len(opened_rooms) == 1
        assert closed_count == 1
        report2 = size.read_json(wf_dir / "reports" / f"{(NOW + timedelta(days=1)).date().isoformat()}.json")
        assert "retained_dev_roots" not in report2
        assert "relay_artifacts" not in report2
        assert sent == []
    finally:
        store.close()


def test_retained_dev_root_lines_paginates_all_three_room_endpoints(tmp_path):
    """Candidate §6 Test 3a (C14): keyset pagination across >1 page on programs, marks, and dev_roots."""
    store, _ = _open_isolated_store(tmp_path, with_relay_schema=False)
    try:
        # 105 sealed programs (>100 -> 2 pages of Room.programs(limit=100)).
        with store.write("state") as tx:
            for idx in range(1, 106):
                tx.execute(
                    """INSERT INTO programs (
                        id, kind, title, started_at, started_by, excluded_families,
                        paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                        lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                        notes_ap, skyview, brief, project_map
                    ) VALUES (
                        ?, 'full', 'Paged', 100.0, 'ses_primary', NULL,
                        NULL, NULL, NULL, NULL, NULL, NULL,
                        'sealed', 200.0, NULL, NULL, NULL,
                        NULL, NULL, NULL, NULL
                    )""",
                    (f"[ap:P{idx:05d}]",),
                )

        # 205 active keep marks (>200 -> 2 pages of Room.marks(limit=200)); P00104 sits on page 2!
        with store.write("mark") as tx:
            for idx in range(1, 102):
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at, version) "
                    "VALUES (?, 'keep', '', '{}', 100.0, NULL, 1)",
                    (f"program:[ap:K{idx:05d}]",),
                )
            for idx in range(1, 105):
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at, version) "
                    "VALUES (?, 'keep', '', '{}', 100.0, NULL, 1)",
                    (f"program:[ap:P{idx:05d}]",),
                )

        # Kept P00104 has an active root (must be excluded by page-2 keep mark);
        # unkept P00105 (on page 2 of programs) has 205 active roots (>200 -> 2 pages of Room.dev_roots).
        with store.write("dev_roots") as tx:
            tx.execute(
                """INSERT INTO dev_roots (
                    root_path, program, kind, repo_path, state,
                    created_by, created_at, removed_at, removed_by
                ) VALUES (?, ?, 'scratch', NULL, 'active', 'ses_w', '2026-12-17T00:00:00Z', NULL, NULL)""",
                ("/tmp/scratch/kept-p00104", "[ap:P00104]"),
            )
            for idx in range(205):
                tx.execute(
                    """INSERT INTO dev_roots (
                        root_path, program, kind, repo_path, state,
                        created_by, created_at, removed_at, removed_by
                    ) VALUES (?, ?, 'scratch', NULL, 'active', 'ses_w', '2026-12-17T01:00:00Z', NULL, NULL)""",
                    (f"/tmp/scratch/p00105-{idx:03d}", "[ap:P00105]"),
                )

        real_room = Room.over(store)

        class _SpyRoom:
            def __init__(self, inner: Room):
                self._inner = inner
                self.calls: dict[str, list[dict[str, Any]]] = {"programs": [], "marks": [], "dev_roots": []}

            def programs(self, **kwargs):
                self.calls["programs"].append(dict(kwargs))
                return self._inner.programs(**kwargs)

            def marks(self, **kwargs):
                self.calls["marks"].append(dict(kwargs))
                return self._inner.marks(**kwargs)

            def dev_roots(self, **kwargs):
                self.calls["dev_roots"].append(dict(kwargs))
                return self._inner.dev_roots(**kwargs)

        spy = _SpyRoom(real_room)
        lines = size.retained_dev_root_lines(room=spy)

        assert len(spy.calls["programs"]) >= 2
        assert spy.calls["programs"][1]["cursor"] is not None
        assert len(spy.calls["marks"]) >= 2
        assert spy.calls["marks"][1]["cursor"] is not None
        assert len(spy.calls["dev_roots"]) >= 2
        assert spy.calls["dev_roots"][1]["cursor"] is not None
        assert all(c["program"] == "[ap:P00105]" for c in spy.calls["dev_roots"])

        assert len(lines) == 205
        assert all("[ap:P00104]" not in line for line in lines)
        assert lines[0] == (
            "Retained dev root: /tmp/scratch/p00105-000 · program [ap:P00105] · kind scratch"
            " · active after seal · created 2026-12-17T01:00:00Z"
        )
        assert lines[-1] == (
            "Retained dev root: /tmp/scratch/p00105-204 · program [ap:P00105] · kind scratch"
            " · active after seal · created 2026-12-17T01:00:00Z"
        )
    finally:
        store.close()


def test_retained_dev_root_lines_fail_closed_on_refused_malformed_and_stuck_pages(tmp_path, monkeypatch):
    """Candidate §6 Test 3b (C6): refused, malformed, missing-cursor, and non-advancing pages never return []."""
    store, _ = _open_isolated_store(tmp_path, with_relay_schema=False)
    try:
        _seed_program(store, "[ap:SEAL01]", kind="full", lifecycle="sealed", sealed_at=200.0)
        _seed_dev_root(store, "/tmp/scratch/seal01-a", "[ap:SEAL01]", kind="scratch")
        real_room = Room.over(store)

        class _FaultRoom:
            def __init__(self, inner: Room, *, programs_fn=None, marks_fn=None, dev_roots_fn=None):
                self._inner = inner
                self._programs_fn = programs_fn
                self._marks_fn = marks_fn
                self._dev_roots_fn = dev_roots_fn

            def programs(self, **kwargs):
                if self._programs_fn is not None:
                    return self._programs_fn(**kwargs)
                return self._inner.programs(**kwargs)

            def marks(self, **kwargs):
                if self._marks_fn is not None:
                    return self._marks_fn(**kwargs)
                return self._inner.marks(**kwargs)

            def dev_roots(self, **kwargs):
                if self._dev_roots_fn is not None:
                    return self._dev_roots_fn(**kwargs)
                return self._inner.dev_roots(**kwargs)

            def program_kind(self, handle):
                return self._inner.program_kind(handle)

        # 1. Refused ok=False on programs, marks, and dev_roots.
        for fault in (
            _FaultRoom(real_room, programs_fn=lambda **kw: {"ok": False, "error": {"code": "store_maintenance"}}),
            _FaultRoom(real_room, marks_fn=lambda **kw: {"ok": False, "error": {"code": "unknown_coverage"}}),
            _FaultRoom(real_room, dev_roots_fn=lambda **kw: {"ok": False, "error": {"code": "store_unreadable"}}),
        ):
            out = size.retained_dev_root_lines(room=fault)
            assert len(out) == 1
            assert out[0].startswith("Retained dev-roots report failed: ")

        # 2. Malformed envelopes: non-list items, non-bool has_more, missing required dev_roots field.
        for fault in (
            _FaultRoom(real_room, programs_fn=lambda **kw: {"ok": True, "items": "not-a-list", "has_more": False}),
            _FaultRoom(real_room, marks_fn=lambda **kw: {"ok": True, "items": [], "has_more": "yes"}),
            _FaultRoom(
                real_room,
                dev_roots_fn=lambda **kw: {
                    "ok": True,
                    "items": [{"root_path": "/tmp/x", "program": "[ap:SEAL01]", "kind": None, "state": "active"}],
                    "has_more": False,
                    "next_cursor": None,
                },
            ),
        ):
            out = size.retained_dev_root_lines(room=fault)
            assert len(out) == 1
            assert out[0].startswith("Retained dev-roots report failed: ")

        # 3. Missing next_cursor when has_more=True.
        missing_cursor = _FaultRoom(
            real_room,
            marks_fn=lambda **kw: {"ok": True, "items": [], "has_more": True, "next_cursor": None},
        )
        out = size.retained_dev_root_lines(room=missing_cursor)
        assert len(out) == 1
        assert out[0].startswith("Retained dev-roots report failed: ")

        # 4. Stuck / non-advancing next_cursor.
        stuck_cursor = _FaultRoom(
            real_room,
            dev_roots_fn=lambda **kw: {
                "ok": True,
                "items": [],
                "has_more": True,
                "next_cursor": "stuck-token",
            },
        )
        out = size.retained_dev_root_lines(room=stuck_cursor)
        assert len(out) == 1
        assert out[0].startswith("Retained dev-roots report failed: ")

        # 5. Room.open() failure when room=None surfaces visibly rather than returning [].
        empty_dir = tmp_path / "empty-engine"
        empty_dir.mkdir()
        monkeypatch.setenv("OC_ENGINE_DIR", str(empty_dir))
        out = size.retained_dev_root_lines()
        assert len(out) == 1
        assert out[0].startswith("Retained dev-roots report failed: ")

        # 6. Inside run_nightly: dev_roots refusal emits failure line + notice while preserving valid status.json.
        sent: list[dict[str, Any]] = []
        nodes = [
            {"id": "root-ms", "name": "Manager Sessions", "note": "", "parent_id": None},
            {"id": "p-seal", "name": "[ap:SEAL01] Sealed", "note": "c" * 50, "parent_id": "root-ms"},
        ]
        runtime = _write_synthetic_runtime(tmp_path, nodes, epoch=12)
        wf_dir = tmp_path / "wfsize-fault"
        refused_dev_roots = _FaultRoom(
            real_room,
            dev_roots_fn=lambda **kw: {"ok": False, "error": {"code": "store_unreadable", "message": "disk err"}},
        )
        rc = size.run_nightly(
            wf_dir,
            NOW,
            runtime=runtime,
            room=refused_dev_roots,
            send_fn=lambda **kw: (sent.append(kw), {"ok": True})[1],
        )
        assert rc == 0
        status_doc = size.read_json(wf_dir / "status.json")
        assert "error" not in status_doc
        assert status_doc["epoch_number"] == 12
        report = size.read_json(wf_dir / "reports" / f"{NOW.date().isoformat()}.json")
        assert len(report["retained_dev_roots"]) == 1
        assert report["retained_dev_roots"][0].startswith("Retained dev-roots report failed: ")
        assert len(sent) == 1
        assert "Retained dev-roots report failed:" in sent[0]["body"]
    finally:
        store.close()


def test_run_nightly_measure_failure_still_reports_retained_dev_roots(tmp_path):
    """Candidate §6 Test 4: measure() failure exits 1, writes status error, and keeps retained-root facts."""
    sent: list[dict[str, Any]] = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"ok": True}

    store, _ = _open_isolated_store(tmp_path, with_relay_schema=False)
    try:
        _seed_program(store, "[ap:SEAL01]", kind="full", lifecycle="sealed", sealed_at=200.0)
        _seed_dev_root(
            store,
            "/tmp/scratch/seal01-failure-path",
            "[ap:SEAL01]",
            kind="scratch",
            created_at="2026-12-17T11:00:00Z",
        )
        room = Room.over(store)
        wf_dir = tmp_path / "wfsize-err"
        missing_runtime = tmp_path / "missing-nexus-runtime"

        rc = size.run_nightly(wf_dir, NOW, runtime=missing_runtime, room=room, send_fn=fake_send)
        assert rc == 1
        status_doc = size.read_json(wf_dir / "status.json")
        assert "error" in status_doc
        assert len(sent) == 1
        assert sent[0]["key"] == f"wfsize:error:{NOW.date().isoformat()}"
        assert (
            "Retained dev root: /tmp/scratch/seal01-failure-path · program [ap:SEAL01] · kind scratch"
            " · active after seal · created 2026-12-17T11:00:00Z"
        ) in sent[0]["body"]
        assert room.programs(include_sealed=True, live=False)["ok"] is True
    finally:
        store.close()


# ------------------------------------------------------------------ S4URTW rev 2 failing-first proofs (Tests 1-3)


def test_report_text_bounds_8500_growth_sources_and_preserves_retained_dev_roots_and_footer(tmp_path):
    """S4URTW §6.3 Test 1: real run_nightly bounds large growth reports, keeps full disk JSON, repeat_bytes, dev roots & footer."""
    sent: list[dict[str, Any]] = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return {"ok": True}

    store, _ = _open_isolated_store(tmp_path, with_relay_schema=False)
    try:
        # 30 open programs (22 will exceed >1 MB program alert threshold; all 30 grow) + 1 sealed unkept with active dev roots.
        for idx in range(1, 31):
            _seed_program(store, f"[ap:PR{idx:04d}]", kind="full", lifecycle="open")
        _seed_program(store, "[ap:SEAL99]", kind="full", lifecycle="sealed", sealed_at=200.0)
        for d_idx in range(3):
            _seed_dev_root(
                store,
                f"/tmp/scratch/seal99-root-{d_idx:02d}",
                "[ap:SEAL99]",
                kind="scratch",
                created_at=f"2026-12-17T10:0{d_idx}:00Z",
            )

        # Day 1 baseline nodes.
        day1_nodes: list[dict[str, Any]] = [
            {"id": "root-ms", "name": "Manager Sessions", "note": "", "parent_id": None},
            {"id": "inbox-box", "name": "Inbox Logs", "note": "", "parent_id": "root-ms"},
        ]
        for idx in range(1, 31):
            day1_nodes.append(
                {"id": f"prog-{idx:02d}", "name": f"[ap:PR{idx:04d}] Program {idx:02d}", "note": "a" * 64, "parent_id": "root-ms"}
            )
        runtime1 = _write_synthetic_runtime(tmp_path, day1_nodes, epoch=100, snapshot_ts="2026-12-15T19:00:00Z", name="rt-day1")

        room = Room.over(store)
        wf_dir = tmp_path / "wfsize-bounded"
        assert size.run_nightly(wf_dir, NOW, runtime=runtime1, room=room, send_fn=fake_send) == 0
        # Day 1 baseline notifies because SEAL99 has 3 retained dev roots.
        assert len(sent) == 1
        sent.clear()

        # Day 2 massive growth: >2 MB document alert, 22 program alerts (>20), 25 node alerts (>20),
        # 30 growing programs (>15), 2,500 growth_sources (including a 300-byte multibyte title),
        # repeat_bytes > 0 (two daily Inbox log pages under inbox-box), and active retained_dev_roots.
        day2_nodes: list[dict[str, Any]] = list(day1_nodes)
        long_mb_title = ("🔥 Huge Multibyte Title — " + "é" * 20 + " · ") * 6  # >300 UTF-8 bytes
        assert len(long_mb_title.encode("utf-8")) > 300
        # 25 node alerts (>=100 KiB each); first 22 also push programs 1..22 past >1 MB each!
        for idx in range(1, 26):
            parent = f"prog-{idx:02d}" if idx <= 22 else "prog-23"
            note_len = 1_050_000 if idx <= 22 else 120_000
            node_title = long_mb_title if idx == 1 else f"Big Node {idx:02d}"
            day2_nodes.append({"id": f"node-alert-{idx:02d}", "name": node_title, "note": "x" * note_len, "parent_id": parent})
        # Remaining programs 24..30 grow below 1 MB (30 growing programs total).
        for idx in range(24, 31):
            day2_nodes.append({"id": f"prog-grow-{idx:02d}", "name": f"Grow {idx:02d}", "note": "g" * 10_000, "parent_id": f"prog-{idx:02d}"})
        # Two new daily Inbox log pages under inbox-box -> first named alert + second counted in repeat_bytes!
        day2_nodes.append(
            {"id": "inbox-log-1", "name": "📜 Inbox log · 2026-12-15", "note": "r" * 110_000, "parent_id": "inbox-box"}
        )
        day2_nodes.append(
            {"id": "inbox-log-2", "name": "📜 Inbox log · 2026-12-16", "note": "r" * 110_000, "parent_id": "inbox-box"}
        )
        # 2,500 smaller growth sources (below 100 KiB node alert threshold), including a >300-byte multibyte title on top one.
        for g_idx in range(2500):
            g_name = long_mb_title if g_idx == 0 else f"Growth Leaf {g_idx:04d}"
            g_size = 50_000 - (g_idx % 500) if g_idx < 30 else 200
            day2_nodes.append({"id": f"src-{g_idx:04d}", "name": g_name, "note": "s" * g_size, "parent_id": "prog-01"})

        runtime2 = _write_synthetic_runtime(tmp_path, day2_nodes, epoch=101, snapshot_ts="2026-12-16T19:00:00Z", name="rt-day2")
        day2 = NOW + timedelta(days=1)
        assert size.run_nightly(wf_dir, day2, runtime=runtime2, room=room, send_fn=fake_send) == 0
        assert len(sent) == 1

        notice_body = sent[0]["body"]
        notice_bytes = len(notice_body.encode("utf-8"))
        report_path = wf_dir / "reports" / f"{day2.date().isoformat()}.json"
        disk_report = size.read_json(report_path)

        # Disk report stays 100% complete and unmodified (all 2,500+ growth_sources, full 300-byte title, all dev roots).
        assert len(disk_report["growth_sources"]) >= 2500
        assert any(row["title"] == long_mb_title.strip() for row in disk_report["growth_sources"])
        assert len(disk_report["program_growth"]) == 30
        assert len(disk_report["retained_dev_roots"]) == 3
        assert disk_report["repeat_bytes"] > 0

        # Notice is structurally bounded (< 24 KiB UTF-8) and keeps every required section and footer.
        assert notice_bytes < 24_000, f"notice UTF-8 bytes {notice_bytes} exceeded 24,000"
        lines = notice_body.splitlines()
        prog_alert_lines = [ln for ln in lines if ln.startswith("Program additions exceed 1 MB: ")]
        src_lines = [ln for ln in lines if ln.startswith("Addition source: ")]
        prog_growth_lines = [ln for ln in lines if ln.startswith("Program [ap:PR")]
        dev_root_lines = [ln for ln in lines if ln.startswith("Retained dev root: ")]

        assert any(ln.startswith("Document additions exceed 2 MB:") for ln in lines)
        assert len(prog_alert_lines) == 20
        assert "... and 2 more program alert(s) covering +" in notice_body
        assert f"; full list in {report_path}" in notice_body
        # 25 regular node alerts + 1 daily inbox log first named = 26 node alerts -> 20 inline + 6 omitted.
        assert "... and 6 more node alert(s) covering +" in notice_body
        assert len(prog_growth_lines) == 15
        assert "... and 15 more growing program(s) covering +" in notice_body
        assert len(src_lines) == 15
        assert "... and " in notice_body and " further growth source(s) covering +" in notice_body
        # 300-byte multibyte title was clipped cleanly in notice lines (not emitted untruncated).
        assert long_mb_title.strip() not in notice_body
        # repeat_bytes, retained_dev_roots, Full local report, and no-acknowledgement footer are NEVER dropped.
        assert any(ln.startswith("Known daily inbox logs: ") for ln in lines)
        assert len(dev_root_lines) == 3
        assert lines[-2] == f"Full local report: {report_path}"
        assert lines[-1] == "This is a size report, not a halt or a repair order. No acknowledgement is needed."

        # Failure-line variant: even under the same 2,500+ growth_sources overflow, a retained-dev-roots Room failure stays verbatim.
        fault_report = {**disk_report, "retained_dev_roots": ["Retained dev-roots report failed: RuntimeError: Room.dev_roots refused"]}
        fault_notice = size.report_text(fault_report, report_path)
        assert len(fault_notice.encode("utf-8")) < 24_000
        assert "Retained dev-roots report failed: RuntimeError: Room.dev_roots refused" in fault_notice
        assert fault_notice.splitlines()[-2] == f"Full local report: {report_path}"
    finally:
        store.close()


def test_wfsize_deleted_message_budget_and_notice_message_negative_postcondition(tmp_path):
    """S4URTW §6.3 Test 2: MESSAGE_BUDGET & notice_message are deleted; _record_failure bounds >25 dev roots with dev_artifacts pointer."""
    assert not hasattr(size, "MESSAGE_BUDGET")
    assert not hasattr(size, "notice_message")

    src_text = (Path(size.__file__)).read_text(encoding="utf-8")
    tree = ast.parse(src_text)
    defined_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined_names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defined_names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined_names.add(node.target.id)
    assert "MESSAGE_BUDGET" not in defined_names
    assert "notice_message" not in defined_names

    sent: list[dict[str, Any]] = []
    extra_lines = [
        f"Retained dev root: /tmp/scratch/fail-root-{idx:02d} · program [ap:SEAL01] · kind scratch · active after seal"
        for idx in range(40)
    ]
    extra_lines.append("Retained dev-roots report failed: RuntimeError: partial page error")
    size._record_failure(
        tmp_path / "wfsize-fail",
        NOW,
        RuntimeError("snapshot missing"),
        extra_lines=extra_lines,
        send_fn=lambda **kw: (sent.append(kw), {"ok": True})[1],
    )
    assert len(sent) == 1
    body = sent[0]["body"]
    lines = body.splitlines()
    assert any("RuntimeError: snapshot missing" in ln for ln in lines)
    fail_idx = lines.index("Retained dev-roots report failed: RuntimeError: partial page error")
    root_indices = [i for i, ln in enumerate(lines) if ln.startswith("Retained dev root: ")]
    assert len(root_indices) == 25
    assert fail_idx < root_indices[0]
    assert "... and 15 more retained dev root(s); full list via oc.sh dev_artifacts list --state active" in lines


def test_wfsize_retained_dev_roots_over_25_and_failure_line_bounded_visibly(tmp_path):
    """S4URTW §6.3 Test 3: report_text keeps failure line verbatim first, emits 25 active dev roots, and appends explicit overflow line."""
    report_path = tmp_path / "reports" / "2026-12-18.json"
    active_roots = [
        f"Retained dev root: /tmp/scratch/root-{idx:02d} · program [ap:SEAL01] · kind scratch · active after seal"
        for idx in range(40)
    ]
    failure_line = "Retained dev-roots report failed: RuntimeError: Room.dev_roots failed"
    # Place failure line AFTER active roots in input to verify failure-first ordering.
    report = {
        "text_bytes": 10_000_000,
        "snapshot_timestamp": "2026-12-18T19:00:00Z",
        "alerts": [],
        "program_growth": [],
        "growth_sources": [],
        "retained_dev_roots": [*active_roots, failure_line],
    }
    text = size.report_text(report, report_path)
    lines = text.splitlines()
    fail_idx = lines.index(failure_line)
    active_emitted = [(i, ln) for i, ln in enumerate(lines) if ln.startswith("Retained dev root: ")]
    assert len(active_emitted) == 25
    assert fail_idx < active_emitted[0][0]
    assert [ln for _, ln in active_emitted] == active_roots[:25]
    assert f"... and 15 more retained dev root(s); full list in {report_path}" in lines
    assert lines[-2] == f"Full local report: {report_path}"
    assert lines[-1] == "This is a size report, not a halt or a repair order. No acknowledgement is needed."
