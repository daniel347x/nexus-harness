"""Unit 2 checkpoint 2d tests for RB-4 narrowed `oc_backend.py` helpers and plain host RPC transport."""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

import oc_backend


def test_helpers_read_only_arguments(capsys):
    assert oc_backend.ap_core("prefix [ap:ABC123] suffix") == "ABC123"
    assert oc_backend.ap_core("no handle") is None
    assert oc_backend.same_socket("[ap:XYZ999]", "title [ap:XYZ999]") is True
    assert oc_backend.same_socket("[ap:XYZ999]", "[ap:OTHER1]") is False
    assert oc_backend.same_socket(None, "[ap:XYZ999]") is False

    err = oc_backend.SeatError("boom", oc_backend.EXIT_ATTENTION, code="test_code")
    assert oc_backend.report(err) == oc_backend.EXIT_ATTENTION
    assert "boom" in capsys.readouterr().err

    oc_backend.composition_warnings({"warnings": ["w-stdout", "w-drift"], "drift": ["w-drift"]})
    cap = capsys.readouterr()
    assert "w-stdout" in cap.out
    assert "w-drift" in cap.err

    # claude_launch_choice validates strictly over model_catalog + own arguments
    choice = oc_backend.claude_launch_choice(model="anthropic/claude-opus-5-5", variant="high")
    assert choice["model"] == "claude-opus-5-5"
    assert choice["effort"] == "high"

    # agy_launch_choice refuses omitted and unsupported variants loudly (zero default / matched[0])
    with pytest.raises(oc_backend.SeatError, match="missing thinking level"):
        oc_backend.agy_launch_choice("antigravity/gemini-4-neon")
    with pytest.raises(oc_backend.SeatError, match="not supported"):
        oc_backend.agy_launch_choice("antigravity/gemini-4-neon", inherited_variant="bogus")


def test_transport_has_no_environment_override_or_pass_window(tmp_path):
    private_sock = tmp_path / "plain.sock"

    # Verify oc_backend has zero environment socket override and zero keeper _pass_window hooks.
    src_backend = inspect.getsource(oc_backend)
    assert "SOCKET_ENV" not in src_backend
    assert "OC_CLAUDE_HOST_SOCKET" not in src_backend
    assert "environ" not in inspect.signature(oc_backend.connect).parameters
    assert not hasattr(oc_backend, "SOCKET_ENV")
    assert not hasattr(oc_backend, "_pass_window")
    assert not hasattr(oc_backend, "_bound_missed")
    assert callable(oc_backend.host_socket)

    # Nonexistent socket fails cleanly with EXIT_NO_HOST (nothing sent)
    with pytest.raises(oc_backend.SeatError) as no_host:
        oc_backend.connect(private_sock, require_seats=True, wait=False)
    assert no_host.value.exit_code == oc_backend.EXIT_NO_HOST

    # Test real HostConnection plain RPC with an injected client
    class FakeClient:
        def __init__(self):
            self.calls = []

        def call(self, method, **params):
            self.calls.append((method, params))
            if method == "health":
                return {"protocol_version": 1, "seat_interface": 1, "host_pid": 42}
            return {"ok": True, "echo": method}

    fc = FakeClient()
    conn = oc_backend.connect(private_sock, client=fc, require_seats=True, wait=False)
    assert conn.socket_path == private_sock
    assert conn.call("ping") == {"ok": True, "echo": "ping"}
    assert [m for m, _ in fc.calls] == ["health", "ping"]


def test_seatbusy_gone():
    deleted = (
        "SeatBusy",
        "is_agy_handle",
        "is_claude_handle",
        "resolve_claude_id",
        "quota_guard",
        "busy_sessions",
        "conductor_fork",
        "counted_seat",
        "seat_cap_refusal",
        "start_lock",
        "_annual_guard_snapshot",
        "journal_guard_refusal",
        "quota_rows",
        "annual_meter_binding",
        "quota_snapshot",
        "_annual_quota_snapshot",
        "_quota_usage",
        "selected_account",
        "DEFAULT_ACCOUNT",
        "credentials_path",
        "account_for_label",
        "asks_questions",
    )
    for name in deleted:
        assert not hasattr(oc_backend, name), f"{name} must be deleted from oc_backend"
