"""Unit 3 C5 locked tests for oc_unbog.py and oc_warm_handoff_check.py."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_unbog as U  # noqa: E402
import oc_warm_handoff_check as W  # noqa: E402
from claude_headless.client import HostError  # noqa: E402

UNBOG_PY = SCRIPTS / "oc_unbog.py"
WARM_CHECK_PY = SCRIPTS / "oc_warm_handoff_check.py"


class _FakeRoom:
    def __init__(self, rows: dict[str, dict], *, error_for: dict[str, tuple[str, str]] | None = None):
        self.rows = rows
        self.error_for = error_for or {}
        self.calls: list[tuple[str, bool]] = []

    def session(self, session_id: str, *, tx=None, live: bool = True) -> dict:
        self.calls.append((session_id, live))
        if session_id in self.error_for:
            code, msg = self.error_for[session_id]
            return {"ok": False, "code": code, "error": msg}
        if session_id not in self.rows:
            return {"ok": False, "code": "not_found", "error": f"session not found: {session_id}"}
        return {"ok": True, "data": dict(self.rows[session_id]), "error": None}


class _FakeClient:
    def __init__(self, *, error: Exception | None = None):
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, **params):
        self.calls.append((method, params))
        if self.error is not None:
            raise self.error
        return {"subtype": "interrupt", "ok": True}


def test_interrupt_no_idle_proof_raw_kill_or_descendants_scan(monkeypatch, capsys):
    """oc_unbog deletes descendants/IDLE_PROOF/stop_idle/raw kill/env socket; warm check uses I-9 and zero stamps."""
    unbog_src = UNBOG_PY.read_text(encoding="utf-8")
    assert not hasattr(U, "descendants")
    assert not hasattr(U, "stop_idle")
    assert not hasattr(U, "IDLE_PROOF")
    for forbidden in (
        "def descendants",
        "IDLE_PROOF",
        "stop_idle",
        "os.kill",
        "OC_CLAUDE_HOST_SOCKET",
        "list_all",
        "/proc",
        "time.sleep",
        "every_record",
        "partition_unsettled",
        "owner_proved_gone",
    ):
        assert forbidden not in unbog_src, f"forbidden token {forbidden!r} still in oc_unbog.py"

    warm_src = WARM_CHECK_PY.read_text(encoding="utf-8")
    for forbidden in (
        "os.kill",
        "vocab.opencode",
        "engine.meta",
        "metadata=",
        "XDG_STATE_HOME",
        "OPENCODE_SERVICE_PORT",
        "OPENCODE_BASE",
        "OPENCODE_PASSWORD",
        "OPENCODE_SERVER_PASSWORD",
        "server.oc_status",
    ):
        assert forbidden not in warm_src, f"forbidden token {forbidden!r} still in oc_warm_handoff_check.py"

    # oc_warm_handoff_check.witness_alive delegates strictly to I-9 read_process and never collapses 'not known'.
    witness = {"pid": 9001, "pid_start": 4444, "boot_id": "boot-xyz"}
    monkeypatch.setattr(W, "read_process", lambda pid, start, boot: "alive")
    assert W.witness_alive(witness) is True
    monkeypatch.setattr(W, "read_process", lambda pid, start, boot: "gone")
    assert W.witness_alive(witness) is False
    monkeypatch.setattr(W, "read_process", lambda pid, start, boot: "not known")
    with pytest.raises(RuntimeError, match="not known"):
        W.witness_alive(witness)

    # oc_unbog.interrupt resolves generation via Room.session(id, live=False) and sends exact host interrupt.
    room = _FakeRoom(
        {"cc-1": {"id": "cc-1", "generation": 4, "engine": "claude"}},
        error_for={"cc-err": ("unknown_coverage", "stale build")},
    )
    client = _FakeClient()
    rc = U.interrupt(client, ["cc-1", "cc-missing", "cc-err"], room=room)
    assert rc == 1
    assert room.calls == [("cc-1", False), ("cc-missing", False), ("cc-err", False)]
    assert len(client.calls) == 1
    method, params = client.calls[0]
    assert method == "interrupt"
    assert params["execution_id"] == "cc-1"
    assert params["generation"] == 4
    assert params["authority"] == U.AUTHORITY
    assert params["cancel_queued"] is True
    out = capsys.readouterr().out
    assert "cc-missing: not found in Room" in out
    assert "cc-err: Room read failed (unknown_coverage" in out

    # Host refusal is printed visibly and never retried.
    refusing_client = _FakeClient(error=HostError("generation_mismatch: stale generation"))
    rc_refuse = U.interrupt(refusing_client, ["cc-1"], room=room)
    assert rc_refuse == 1
    assert len(refusing_client.calls) == 1
    assert "host refused: HostError" in capsys.readouterr().out

    # CLI `interrupt` binds fixed Client() ignoring any ambient socket env var.
    created_args: list[tuple] = []

    def fake_client_ctor(*args, **kwargs):
        created_args.append((args, kwargs))
        return _FakeClient()

    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", "/tmp/ignored-ambient.sock")
    monkeypatch.setattr(U, "Client", fake_client_ctor)
    monkeypatch.setattr(U, "interrupt", lambda client, ids: 0)
    assert U.main(["interrupt", "cc-1"]) == 0
    assert created_args == [((), {})]
