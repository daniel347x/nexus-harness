"""Warm Hub publication regressions, with private stores and inert native launch."""
from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
import sys
from types import MappingProxyType

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_room_hub as module
from app_room_hub import HubSnapshot, HubRefreshTimeout, thaw
from test_app_room_hub import answer, fake, real_hub, http_hub


@pytest.fixture(autouse=True)
def prove_private_engine(_private_engine_store, tmp_path):
    """Prove the default writer path is private before any scenario opens a Store."""
    from engine.store import default_path
    folder = Path(os.environ["OC_ENGINE_DIR"]).resolve()
    assert folder.is_relative_to(tmp_path.resolve())
    assert default_path().resolve() == folder / "engine.sqlite3"
    assert os.environ["OC_ENGINE_SENDS"] == "off"


@contextmanager
def freeze_work(monkeypatch, *, ceiling=None):
    """Count actual owner recursion, not elapsed time on a shared test machine."""
    original = module.freeze
    calls = []
    tripped = False

    def counted(value, *args, **kwargs):
        nonlocal tripped
        calls.append(type(value).__name__)
        if ceiling is not None and len(calls) > ceiling and not tripped:
            tripped = True
            raise AssertionError("An unchanged snapshot exceeded its recursive work budget.")
        return original(value, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(module, "freeze", counted)
        yield calls


def wide_publication(hub, *, size=12000):
    """The copy's two wide session maps, with real private-fixture row shapes."""
    shot = hub._lap()
    assert shot.status == "ready", shot.reasons
    session = thaw(next(iter(shot.sessions_by_id.values())))
    evidence = thaw(next(iter(shot.engine_rows_by_id.values())))
    sessions, rows = {}, {}
    for number in range(size):
        sid = f"ses_freeze_{number}"
        sessions[sid] = {**session, "id": sid}
        rows[sid] = {**evidence, "id": sid}
    shot = replace(shot, sessions_by_id=sessions, engine_rows_by_id=rows)
    hub._publish(shot)
    return shot


def test_idle_publication_reuses_owned_graphs_without_recursive_row_work(real_hub, monkeypatch):
    first = wide_publication(real_hub)
    with freeze_work(monkeypatch) as calls:
        second = real_hub._lap()
    assert second.status == "ready", second.reasons
    assert len(calls) < 100, len(calls)
    for name in ("sessions_by_id", "engine_rows_by_id", "programs_by_handle",
                 "marks", "seals_latest", "seal_queue", "placements",
                 "pauses_by_program", "program_names"):
        assert getattr(second, name) is getattr(first, name), name
    assert second.cursor == first.cursor
    assert not real_hub._in_hub_io.active
    assert "previous" not in vars(second)


def test_changed_row_copies_new_inputs_and_keeps_the_unchanged_frozen_body(fake, monkeypatch):
    records = {
        sid: {"id": sid, "facts": {"card1": {"work": {"open_tools": list(range(1000))}}}}
        for sid in ("ses_first", "ses_second")
    }
    monkeypatch.setattr(module.Room, "session_evidence", lambda room, ids: answer(
        data={"rows": {sid: records[sid] for sid in ids}, "writer": {"stalled": False}}))
    first = fake.hub._lap()
    new = {"id": "ses_first", "phase": "waiting", "assessment": {"work": {"turn_live": False}}}
    fake.changed["ses_first"] = new
    records["ses_first"] = {"id": "ses_first", "facts": {"card1": {"generation": 2}}}
    fake.events.append({"id": 2, "kind": "session.changed", "session": "ses_first", "program": None})
    fake.state.head = 2
    with freeze_work(monkeypatch) as calls:
        second = fake.hub._lap()
    assert second.status == "ready", second.reasons
    assert len(calls) < 300, len(calls)
    assert second.sessions_by_id["ses_second"] is first.sessions_by_id["ses_second"]
    assert second.engine_rows_by_id["ses_second"] is first.engine_rows_by_id["ses_second"]
    assert second.sessions_by_id["ses_first"]["phase"] == "waiting"
    assert second.engine_rows_by_id["ses_first"]["facts"]["card1"]["generation"] == 2
    new["assessment"]["work"]["turn_live"] = True
    records["ses_first"]["facts"]["card1"]["generation"] = 9
    assert second.sessions_by_id["ses_first"]["assessment"]["work"]["turn_live"] is False
    assert second.engine_rows_by_id["ses_first"]["facts"]["card1"]["generation"] == 2
    with pytest.raises(TypeError):
        second.sessions_by_id["ses_first"]["phase"] = "running"


def test_external_mapping_proxy_is_still_copied_and_detached():
    source = {"nested": {"items": [1]}}
    shot = HubSnapshot(status="ready", sessions_by_id=MappingProxyType(source))
    source["nested"]["items"].append(2)
    source["new"] = {}
    assert thaw(shot.sessions_by_id) == {"nested": {"items": [1]}}


def launch_ports(httpd, tmp_path):
    from claude_launch import SessionNames
    from claude_live import ClaudeFacade
    from claude_reader import ClaudeReader
    from test_claude_launch import FakeHost, fake_run_launch
    names, host, seen = SessionNames(), FakeHost(), []
    httpd.claude_reader = ClaudeFacade(
        ClaudeReader([{"id": "fixture", "root": str(tmp_path)}]), host, names=names)
    httpd.claude_launch_client = host
    httpd.claude_host_starter = lambda: pytest.fail("An inert host must never start a process.")
    httpd.claude_run_launch = fake_run_launch(names, seen)
    return names, host, seen


def launch_body():
    from test_claude_launch import NEW
    return {"schemaVersion": 1, "backend": "claude", "nativeUuid": NEW,
            "name": "Manager-Session-183", "managerSession": "183",
            "model": "claude-opus-5-5", "effort": "high"}


def test_wide_name_commit_reaches_the_real_launch_route_before_native_admission(
        real_hub, monkeypatch, tmp_path):
    first = wide_publication(real_hub)
    with http_hub(real_hub) as (httpd, request):
        names, host, seen = launch_ports(httpd, tmp_path)
        with freeze_work(monkeypatch, ceiling=2000) as calls:
            code, body, _ = request("/api/claude/launch-manager", "POST", launch_body())
        assert code == 200, body
        assert real_hub.snapshot().cursor > first.cursor
        assert real_hub.snapshot().sessions_by_id is first.sessions_by_id
        assert names.manager_session(launch_body()["nativeUuid"]) == "183"
        assert seen[0]["name_at_launch"] == "Manager-Session-183"
        assert seen[0]["manager_session_at_launch"] == "183"
        assert body["sent"] is False
        assert [method for method, _ in host.calls].count("launch") == 1
        assert len(host.records) == 1
        assert len(calls) < 2000


def test_wide_mark_commit_publishes_its_actual_revision_without_refreezing_sessions(
        real_hub, monkeypatch):
    first = wide_publication(real_hub)
    with http_hub(real_hub) as (_, request):
        with freeze_work(monkeypatch, ceiling=2000) as calls:
            code, body, _ = request("/api/marks/bookmarks", "POST", {
                "schemaVersion": 1, "set": {"program:P00000": {}}})
        assert code == 200, body
        assert "program:P00000" in body["entries"]
        second = real_hub.snapshot()
        assert second.cursor > first.cursor
        assert second.marks["bookmarks"].revision != first.marks["bookmarks"].revision
        assert second.sessions_by_id is first.sessions_by_id
        assert len(calls) < 2000


def test_failed_name_refresh_has_no_orphan_and_same_uuid_retry_launches_once(
        real_hub, monkeypatch, tmp_path):
    assert real_hub._lap().status == "ready"
    with http_hub(real_hub) as (httpd, request):
        names, host, seen = launch_ports(httpd, tmp_path)
        refresh = real_hub.refresh_domain_sync
        committed = []

        def fail(event_id, timeout=2.0):
            committed.append(event_id)
            raise HubRefreshTimeout("The committed name is not yet published.", committed_event_id=event_id)

        with monkeypatch.context() as patch:
            patch.setattr(real_hub, "refresh_domain_sync", fail)
            code, body, _ = request("/api/claude/launch-manager", "POST", launch_body())
        assert code == 503 and body["committed"] is True and body["snapshot_fresh"] is False
        assert body["committed_event_id"] == committed[0]
        assert host.calls == [] and host.records == {} and seen == []
        shot = refresh(committed[0])
        assert shot.cursor >= committed[0]
        assert names.get(launch_body()["nativeUuid"]) == "Manager-Session-183"
        for already in (False, True):
            code, body, _ = request("/api/claude/launch-manager", "POST", launch_body())
            assert code == 200, body
            assert body["sent"] is False
            assert body["alreadyLaunched"] is already
        assert len(host.records) == 1
        assert len(seen) == 2
