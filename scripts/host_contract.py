"""A contract double for the Claude host, for tests of every caller's host call.

Each ``call(method, **params)`` goes through the REAL ``Host.dispatch``: its verb table, its
``ipc_params_fit`` / ``ipc_session_target`` checks against the real method signatures, and the real
Neon dispatcher for ``antigravity``. Only the effects are replaced: the verb's method records what
reached it (``reached``) and answers a small fixed reply, so nothing spawns and no store is touched.
A caller whose parameter names drift from the host's fails here with the host's own named refusal,
instead of a TypeError or KeyError that the wire envelope hides.
"""
from __future__ import annotations

import asyncio
from typing import Any

from claude_headless.antigravity import Runtime as NeonRuntime
from claude_headless.host import Host

HOST_METHODS = ("launch", "fork", "resume", "stop_session", "use_account", "account_status", "interrupt_all")
SYNC_METHODS = ("use_account", "account_status")
NEON_METHODS = ("launch", "fork", "resume", "load", "close", "drain")


class _Session:
    def __init__(self, owner: "ContractHost", execution_id: Any, generation: Any) -> None:
        self.owner, self.execution_id, self.generation = owner, execution_id, generation

    async def run_control(self, subtype: str, request: Any = None, *, request_id: str | None = None) -> dict:
        self.owner.reached.append((subtype, {"execution_id": self.execution_id, "generation": self.generation,
                                             **dict(request or {})}))
        return {"ok": True, "subtype": subtype}

    async def send(self, **values: Any) -> dict:
        self.owner.reached.append(("send", {"execution_id": self.execution_id, **values}))
        return {"ok": True}


class ContractHost:
    """Run callers' host calls through the real dispatcher; record what reached each verb."""

    def __init__(self, replies: dict[str, Any] | None = None) -> None:
        self.reached: list[tuple[str, dict[str, Any]]] = []
        self.replies = dict(replies or {})
        host = object.__new__(Host)
        host.stopping = False
        host._require_session = lambda execution_id, generation: _Session(self, execution_id, generation)
        for name in HOST_METHODS:
            setattr(host, name, self._recorder(name, sync=name in SYNC_METHODS))
        neon = object.__new__(NeonRuntime)
        neon._require_session = lambda execution_id, generation: _Session(self, execution_id, generation)
        for name in NEON_METHODS:
            setattr(neon, name, self._recorder("antigravity:" + name, sync=False))
        host.antigravity = neon
        self.host = host

    def _recorder(self, name: str, *, sync: bool):
        def reply(params: dict[str, Any]) -> Any:
            self.reached.append((name, dict(params)))
            answer = self.replies.get(name)
            return answer(params) if callable(answer) else (answer if answer is not None else {"ok": True})

        if sync:
            return lambda **params: reply(params)

        async def record(**params: Any) -> Any:
            return reply(params)

        return record

    def call(self, method: str, **params: Any) -> Any:
        params.pop("connect_wait", None)  # a client transport option, never sent to the host
        return asyncio.run(self.host.dispatch({"method": method, "params": params}))

    request = call
