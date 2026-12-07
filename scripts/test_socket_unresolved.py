"""E2.2: a stamped socket missing on two consecutive passes raises once and clears when read."""
from __future__ import annotations

from engine.seats import queue
from engine.meta.feeds import WorkflowyRecords
import pytest
from test_engine_meta import C1, T0, build, card

SOCKET = "[ap:MISS01]"


def test_two_passes_raise_and_reading_socket_clears():
    meta, feeds, _ = build()
    feeds["claude"].put(card(C1, socket=SOCKET, busy=True, generation=3, labels={"lifetime_class": "job"}))
    assert meta.step(T0)["errors"] == []
    assert queue.open_items(queue.read(meta.store, "watch")) == []
    assert meta.step(T0 + 5)["errors"] == []
    [opened] = queue.open_items(queue.read(meta.store, "watch"))
    assert opened["item"]["key"] == [C1, 3, "socket_unresolved"]
    assert opened["source"] == "program_core" and opened["default"]["how"] == "close"
    feeds["records"].sockets[SOCKET] = {"id": "socket-node", "name": SOCKET, "note": "session_role: IMPLEMENTER"}
    assert meta.step(T0 + 10)["errors"] == []
    assert queue.open_items(queue.read(meta.store, "watch")) == []
    assert queue.read(meta.store, "watch")["items"][str(opened["n"])]["cleared_at"] == T0 + 10


def test_an_unreadable_socket_is_not_a_missing_node():
    meta, feeds, _ = build()
    feeds["claude"].put(card(C1, socket=SOCKET, busy=True, generation=3))

    def unread(*_):
        raise ConnectionError("Workflowy unavailable")

    feeds["records"].socket = unread
    for now in (T0, T0 + 5):
        assert meta.step(now)["errors"]
        assert queue.open_items(queue.read(meta.store, "watch")) == []


def test_the_production_socket_reader_only_returns_none_for_not_found(monkeypatch):
    import asyncio

    class Workflowy:
        code = "not_found"

        async def read_note_text(self, handle):
            return '{"success": false, "error": {"code": "' + self.code + '", "message": "unavailable"}}'

    wf, records = Workflowy(), WorkflowyRecords()
    monkeypatch.setattr(records, "_run", lambda work: asyncio.run(work(wf)))
    assert records.socket(SOCKET) is None
    wf.code = "unknown_target_tab"
    with pytest.raises(RuntimeError, match="unknown_target_tab"):
        records.socket(SOCKET)
