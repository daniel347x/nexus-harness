"""Proof tests for oc_vitals.py U9-P8/U9-P12/U9-P13 invariants."""
from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

from claude_headless.host import SOCKET_PATH as HOST_SOCKET_PATH
from engine.room import Room
from engine.store import Store
import oc_vitals as v
import workflowy_endpoint as we


def test_host_socket_matches_claude_headless_host_declaration():
    assert v.HOST_SOCKET == HOST_SOCKET_PATH


def test_opencode_probe_reads_only_api_info_never_session_active(monkeypatch):
    seen_paths: list[str] = []

    def fake_oc_raw(method, path, *args, **kwargs):
        seen_paths.append(f"{method} {path}")
        assert "timeout" not in kwargs
        return 200, {"data": {"pid": 4242}}

    import oc_client
    monkeypatch.setattr(oc_client, "oc_raw", fake_oc_raw)
    result = v.opencode_probe()
    assert seen_paths == ["GET /api/info"]
    assert result["pid"] == 4242
    assert result["answer_ms"] >= 0
    assert "active" not in result


def test_opencode_active_probe_reads_room_open_sessions():
    from engine.purge.schema import ensure as ensure_purge
    from engine.state.schema import ensure as ensure_state

    store = Store.memory()
    ensure_state(store)
    # [ap:40QKKD] rev 5 §2.2: Room.running_sessions projects purge_state from purges.
    ensure_purge(store)
    room = Room.over(store)
    try:
        # [ap:40QKKD] rev 5 §2.1/§2.2: close_requested_at retired; Room.running_sessions filters live_state='running'.
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, holds_seat, covered_seq, close_on_done, started_at, live_state)
                   VALUES
                   ('ses_open_1', 'opencode', 'worker', 0, 0, 0, 100.0, 'running'),
                   ('ses_open_2', 'opencode', 'worker', 0, 0, 0, 101.0, 'running'),
                   ('ses_closed', 'opencode', 'worker', 0, 0, 0, 90.0, 'stopped'),
                   ('cc-open-1', 'claude', 'worker', 0, 0, 0, 102.0, 'running')"""
            )
        assert v.opencode_active_probe(room=room) == 2
    finally:
        store.close()


def test_workflowy_endpoint_removed_from_oc_vitals_and_delegates_to_shared_module(tmp_path):
    assert not hasattr(v, "workflowy_endpoint")
    missing_cfg = tmp_path / "missing-opencode.json"
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        v.daemon_control(config_path=missing_cfg)
    assert exc.value.code == "workflowy_endpoint_not_declared"

    with pytest.raises(we.WorkflowyEndpointError) as exc2:
        v.workflowy_read(config_path=missing_cfg)
    assert exc2.value.code == "workflowy_endpoint_not_declared"


def test_deadlines_and_deleted_fields_absent_from_oc_vitals():
    for deleted in ("LOCAL_WAIT", "WORKFLOWY_WAIT", "TASKLIST_WAIT", "OVERALL_WAIT"):
        assert not hasattr(v, deleted)
    src = Path(v.__file__).read_text(encoding="utf-8")
    for forbidden in ("/api/session/active", "rows_behind_sets", "OC_VITALS_DIR",
                      "past_grace", "closes_in_flight", "close_stuck"):
        assert forbidden not in src
