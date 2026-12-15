"""oc_unbog: operator host-native interrupt via Room.session and fixed host Client()."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import oc_unbog as U  # noqa: E402
from claude_headless.client import HostError  # noqa: E402


class FakeRoom:
    def __init__(self, rows: dict[str, dict]):
        self.rows = rows

    def session(self, session_id: str, *, tx=None, live: bool = True) -> dict:
        if session_id not in self.rows:
            return {"ok": False, "code": "not_found", "error": f"session not found: {session_id}"}
        return {"ok": True, "data": dict(self.rows[session_id]), "error": None}


class FakeClient:
    def __init__(self, *, interrupt_error: str | None = None):
        self.interrupt_error = interrupt_error
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, **params):
        self.calls.append((method, params))
        if method == "interrupt":
            if self.interrupt_error:
                raise HostError(self.interrupt_error)
            return {"request_id": "r-1", "state": "replied", "settlement": {"settled": False}}
        raise AssertionError(method)


def test_interrupt_uses_room_generation_and_skips_unknown_ids(capsys):
    room = FakeRoom({"cc-1": {"id": "cc-1", "generation": 3, "engine": "claude"}})
    client = FakeClient()
    assert U.interrupt(client, ["cc-1", "cc-missing"], room=room) == 1
    sent = [p for m, p in client.calls if m == "interrupt"]
    assert len(sent) == 1 and sent[0]["execution_id"] == "cc-1" and sent[0]["generation"] == 3
    assert sent[0]["authority"] and sent[0]["cancel_queued"] is True
    out = capsys.readouterr().out
    assert "cc-missing: not found in Room" in out
    assert "receipt request_id=r-1" in out


def test_interrupt_succeeds_exit_zero_for_valid_sessions(capsys):
    room = FakeRoom({"cc-1": {"id": "cc-1", "generation": 2, "engine": "claude"}})
    client = FakeClient()
    assert U.interrupt(client, ["cc-1"], room=room) == 0
    assert len(client.calls) == 1


def test_interrupt_prints_host_refusal_and_never_retries(capsys):
    room = FakeRoom({"cc-1": {"id": "cc-1", "generation": 3, "engine": "claude"}})
    client = FakeClient(interrupt_error="stale generation")
    assert U.interrupt(client, ["cc-1"], room=room) == 1
    assert [m for m, _ in client.calls].count("interrupt") == 1
    assert "host refused" in capsys.readouterr().out


def test_usage_and_deferred_verbs_exit_2(capsys):
    assert U.main([]) == 2
    assert "oc.sh unbog interrupt" in capsys.readouterr().out
    assert U.main(["interrupt"]) == 2
    assert "usage: oc.sh unbog interrupt" in capsys.readouterr().out
    for verb in ("show", "stop-covered", "watch"):
        assert U.main([verb]) == 2
        assert "deferred to Unit 3 3l" in capsys.readouterr().out
    assert U.main(["stop-idle", "cc-1"]) == 2
