"""C1 (P1 [ap:NQ6Z23] §6 R6): Meta's Antigravity adapter `HostAntigravity` follows H1's `select` and `inputs` pages
(`has_more` / `next_after`), and `complete` keeps its meaning. Today's whole answers stay one request each.
In-memory host doubles only."""
from __future__ import annotations

from engine.meta.feeds import HostAntigravity, MemoryAntigravity

PROGRAM = "[ap:FEEDPG]"


def eid(n: int) -> str:
    return f"agy-{n:08x}-0000-4000-8000-000000000000"


class PagedAntigravity(MemoryAntigravity):
    """MemoryAntigravity's stored facts, answered as H1 pages them: `select` in host_uuid order and `inputs` in
    acceptance order, at most PAGE a page, continued with `after = next_after` (P1 §5.8)."""
    PAGE = 200

    def __init__(self, **kw):
        super().__init__(**kw)
        self.asked: list[dict] = []

    def call(self, method, *, wait=None, **params):
        if method == "antigravity":
            self.asked.append(dict(params))
        return super().call(method, wait=wait, **params)

    def _select(self, by, value, after=None):
        rows = sorted(super()._select(by, value)["rows"], key=lambda c: c["host_uuid"])
        rest = [r for r in rows if after is None or r["host_uuid"] > after]
        page = rest[:self.PAGE]
        more = len(rest) > len(page)
        return {"store": self.store, "rows": page, "has_more": more,
                "next_after": page[-1]["host_uuid"] if more else None, "version": self.head}

    def _inputs(self, execution_id, seen=None, newest=None, after=None):
        whole = super()._inputs(execution_id, seen, newest)
        items = whole["inputs"]
        start = 0 if after is None else next(i for i, x in enumerate(items) if x["id"] == after) + 1
        page = items[start:start + self.PAGE]
        more = start + len(page) < len(items)
        return {"inputs": page, "complete": whole["complete"], "has_more": more,
                "next_after": page[-1]["id"] if more else None, "version": self.head}


class TodayAntigravity(MemoryAntigravity):
    """MemoryAntigravity as it is: today's host's whole `{store, rows}` and `{complete, inputs}`."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.asked: list[dict] = []

    def call(self, method, *, wait=None, **params):
        if method == "antigravity":
            self.asked.append(dict(params))
        return super().call(method, wait=wait, **params)


def fill(host, cards=450, inputs=450):
    for n in range(cards):
        host.put(eid(n), program=PROGRAM, phase="done")
    for n in range(inputs):
        host.take_input(eid(0), f"m-{n:04d}", {"sender_kind": "script", "n": n}, at=1000.0 + n)
    return host


def test_a_450_card_select_arrives_whole_across_pages():
    paged, today = fill(PagedAntigravity()), fill(TodayAntigravity())
    got = HostAntigravity(paged).select("program", PROGRAM)
    assert [c["execution_id"] for c in got] == [eid(n) for n in range(450)]
    assert got == HostAntigravity(today).select("program", PROGRAM)
    assert [a.get("after") for a in paged.asked] == [None, eid(199)[4:], eid(399)[4:]]
    assert today.asked == [{"operation": "select", "by": "program", "value": PROGRAM}]


def test_a_450_input_interval_arrives_whole_across_pages_and_complete_keeps_its_meaning():
    paged, today = fill(PagedAntigravity()), fill(TodayAntigravity())
    got, complete = HostAntigravity(paged).inputs(eid(0), None, "m-0449")
    assert complete is True and [i["id"] for i in got] == [f"m-{n:04d}" for n in range(450)]
    assert (got, complete) == HostAntigravity(today).inputs(eid(0), None, "m-0449")
    assert [a.get("after") for a in paged.asked] == [None, "m-0199", "m-0399"]
    assert today.asked == [{"operation": "inputs", "execution_id": eid(0), "seen": None, "newest": "m-0449"}]
    # A middle interval, and Meta's own `after` (a recency, never the page cursor) is not sent to the host.
    paged.asked.clear()
    got, complete = HostAntigravity(paged).inputs(eid(0), "m-0009", "m-0420", after=123.0)
    assert complete is True and [i["id"] for i in got] == [f"m-{n:04d}" for n in range(10, 421)]
    assert [a.get("after") for a in paged.asked] == [None, "m-0209", "m-0409"]


def test_an_unknown_boundary_is_still_the_doubt_rule_in_one_request():
    paged = fill(PagedAntigravity())
    got, complete = HostAntigravity(paged).inputs(eid(0), "m-unknown", "m-0449")
    assert (got, complete) == ([{"id": "m-0449", "stamp": None, "read": False}], False)
    assert len(paged.asked) == 1


def test_a_session_by_exact_id_is_one_select():
    paged = fill(PagedAntigravity())
    assert HostAntigravity(paged).session(eid(7))["execution_id"] == eid(7)
    assert paged.asked == [{"operation": "select", "by": "execution_id", "value": eid(7)}]
