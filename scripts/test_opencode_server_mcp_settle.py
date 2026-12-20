"""The restart's MCP readiness read: a lazily booting location is asked again until Workflowy's server settles.

OpenCode 2.6.6 answers GET /api/info before its location has registered its MCP servers, so the first GET /api/mcp
after a restart can list none (2026-12-20, the 2.5.1 -> 2.6.6 warm restart: Workflowy connected about a second later).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opencode_server  # noqa: E402


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def reader(*answers):
    calls = []

    def get(path, timeout=None):
        calls.append((path, timeout))
        return answers[min(len(calls), len(answers)) - 1]
    return get, calls


def test_an_empty_then_pending_answer_is_asked_again_until_workflowy_settles():
    clock = Clock()
    get, calls = reader([], [{"name": "workflowy", "status": {"status": "pending"}}],
                        [{"name": "workflowy", "status": {"status": "connected"}},
                         {"name": "ssh-gpu1", "status": {"status": "connected"}}])
    states = opencode_server.read_mcp_states(get=get, sleep=clock.sleep, clock=clock)
    assert states == {"workflowy": "connected", "ssh-gpu1": "connected"}
    assert calls == [("/api/mcp", 60)] * 3


def test_a_settled_state_is_returned_at_once_whatever_it_is():
    for status in ("connected", "failed", "disabled", "needs_auth"):
        clock = Clock()
        get, calls = reader([{"name": "workflowy", "status": {"status": status}}])
        assert opencode_server.read_mcp_states(get=get, sleep=clock.sleep, clock=clock) == {"workflowy": status}
        assert len(calls) == 1


def test_the_settle_deadline_returns_the_last_answer():
    clock = Clock()
    get, calls = reader([{"name": "ssh-gpu1", "status": {"status": "connected"}}])
    states = opencode_server.read_mcp_states(5.0, get=get, sleep=clock.sleep, clock=clock)
    assert states == {"ssh-gpu1": "connected"}
    assert len(calls) == 6 and clock.now == 5.0
