"""C1 (P1 [ap:NQ6Z23] §6 R6): History's Neon reads follow H1's pages. `reduce_antigravity` loops `inputs` on
`has_more` / `next_after`, and `Sources.antigravity_list` loops the role `select`; a fixture execution with 450 inputs,
and 450 role-selected cards, reduce exactly as the unpaged (today's) answers do. In-memory host doubles only."""
from __future__ import annotations

import dataclasses
import uuid

import oc_history

EID = "agy-77777777-7777-4777-8777-777777777777"
COUNT = 450
AUTOMATED = ("script", "engine", "desk", "inbox", "allocator", "worker", "helper", "conductor", "seat")


def message(n: int) -> str:
    return str(uuid.UUID(int=(7 << 120) + n))


def rows():
    out = []
    for n in range(COUNT):
        out.append({"kind": "user", "uuid": message(n), "text": f"input {n}", "time": 1_700_000_000 + 2 * n,
                    "generation": 1, "step_index": 2 * n})
        out.append({"kind": "assistant", "uuid": str(uuid.UUID(int=(8 << 120) + n)), "text": f"answer {n}",
                    "time": 1_700_000_001 + 2 * n, "generation": 1, "step_index": 2 * n + 1,
                    "model": "gemini-4-neon"})
    return out


def inputs():
    return [{"id": message(n), "generation": 1, "accepted_at": 1_700_000_000 + 2 * n, "status": "responded",
             "consumed": True, "completed": True, "read": True,
             "stamp": {"sender_kind": AUTOMATED[n % len(AUTOMATED)] if n % 3 == 0 else "human"}}
            for n in range(COUNT)]


def cards():
    return [{"execution_id": f"agy-{str(uuid.UUID(int=n + 1))}", "host_uuid": str(uuid.UUID(int=n + 1)),
             "role": "conductor", "program": "[ap:HISTPG]"} for n in range(COUNT)]


class NeonHost:
    """The host's stored Neon reads: `events` pages as today; `inputs` and `select` whole (today) or paged (H1)."""

    def __init__(self, paged: bool, page: int = 200):
        self.paged, self.page, self.asked = paged, page, []
        self.rows, self.inputs, self.cards = rows(), inputs(), cards()

    def _pages(self, items, key, after):
        start = 0 if after is None else next(i for i, x in enumerate(items) if x[key] == after) + 1
        part = items[start:start + self.page]
        more = start + len(part) < len(items)
        return part, more, (part[-1][key] if more else None)

    def call(self, method, *, wait=None, **params):
        assert method == "antigravity" and wait is False
        op = params.pop("operation")
        self.asked.append((op, dict(params)))
        if op == "events":
            offset, limit = params["offset"], params["limit"]
            nxt = offset + limit if offset + limit < len(self.rows) else None
            return {"execution_id": EID, "epoch": 1, "total": len(self.rows), "store": "store-1",
                    "generation": 1, "rows": self.rows[offset:offset + limit], "next_offset": nxt}
        if op == "receipt":
            n = next(i for i, x in enumerate(self.inputs) if x["id"] == params["message_uuid"])
            return {"generation": 1, "consumed": True, "consumption_step": 2 * n}
        if op == "inputs":
            assert params.get("execution_id") == EID
            if not self.paged:
                assert set(params) == {"execution_id"}
                return {"complete": True, "inputs": list(self.inputs)}
            part, more, nxt = self._pages(self.inputs, "id", params.get("after"))
            return {"inputs": part, "complete": True, "has_more": more, "next_after": nxt, "version": 5}
        assert op == "select" and params["by"] == "role"
        selected = [c for c in self.cards if c["role"] == params["value"]]
        if not self.paged:
            assert set(params) == {"by", "value"}
            return {"store": "store-1", "rows": selected}
        part, more, nxt = self._pages(selected, "host_uuid", params.get("after"))
        return {"store": "store-1", "rows": part, "has_more": more, "next_after": nxt, "version": 5}


def sources(host, tmp_path):
    src = oc_history.Sources(tmp_path)
    src._host = host
    return src


def test_450_inputs_reduce_exactly_as_the_unpaged_reduction(tmp_path):
    record = {"execution_id": EID, "cwd": "/w", "first_launched_at": 1_700_000_000}
    paged, today = NeonHost(paged=True), NeonHost(paged=False)
    got = sources(paged, tmp_path).antigravity_reduce(record)
    want = sources(today, tmp_path).antigravity_reduce(record)
    assert dataclasses.asdict(got) == dataclasses.asdict(want)
    assert sum(t.get("origin") == "synthetic" for t in got.turns) == len(range(0, COUNT, 3))
    asked = [(op, p.get("after")) for op, p in paged.asked if op == "inputs"]
    assert asked == [("inputs", None), ("inputs", message(199)), ("inputs", message(399))]
    assert [op for op, _ in today.asked].count("inputs") == 1


def test_450_role_selected_cards_list_exactly_as_the_unpaged_select(tmp_path):
    paged, today = NeonHost(paged=True), NeonHost(paged=False)
    got = sources(paged, tmp_path).antigravity_list("conductor")
    assert got == sources(today, tmp_path).antigravity_list("conductor") == cards()
    assert [p.get("after") for _, p in paged.asked] == [None, cards()[199]["host_uuid"], cards()[399]["host_uuid"]]
    assert today.asked == [("select", {"by": "role", "value": "conductor"})]
