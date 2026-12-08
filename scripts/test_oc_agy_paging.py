"""Post-R7 (P1 [ap:NQ6Z23] §5.8, Ledger CF-12): `oc_agy.select`, `records` and `sessions_on_socket` follow H1's
paged dict contract (`{rows, has_more, next_after, version}`), and `records` rejects retired bare-array `list`
answers as malformed. Synthetic host doubles only; no host socket is touched."""
import re
import uuid
from pathlib import Path

import pytest

import oc_agy
import oc_backend
import oc_seat

PROGRAM = "[ap:PAGED1]"
SOCKET = "[ap:PAGESK]"
MANAGER = "agy-99999999-9999-4999-8999-999999999999"
TODAY_OPS = ["launch", "state", "list", "receipt", "context", "changes", "select", "inputs", "events",
             "turn_reply", "close", "fork", "resume", "load"]


def card(n, **fields):
    host_uuid = str(uuid.UUID(int=n + 1))
    return {"execution_id": "agy-" + host_uuid, "host_uuid": host_uuid, "program": PROGRAM, "socket": SOCKET,
            "parent": MANAGER, "forked_from": MANAGER, "occupied": True, "created_at": 1000 + n, **fields}


class PagedHost:
    """H1's stored inventory: `select` and filtered `list` in host_uuid order, at most `page` rows a page."""
    health = {"protocol_version": 1, "antigravity_interface": 1,
              "antigravity_operations": TODAY_OPS + ["card", "resolve", "delivery"]}

    def __init__(self, cards, page=200):
        self.cards, self.page, self.calls = sorted(cards, key=lambda c: c["host_uuid"]), page, []

    def call(self, method, **params):
        assert method == "antigravity"
        op = params.pop("operation")
        self.calls.append((op, dict(params)))
        after = params.pop("after", None)
        if op == "select":
            assert set(params) == {"by", "value"}
            rows = [c for c in self.cards if c.get(params["by"]) == params["value"]]
        else:
            assert op == "list" and (params.get("socket") or params.get("execution_ids"))
            rows = [c for c in self.cards if (params.get("socket") is None or c["socket"] == params["socket"])
                    and (params.get("execution_ids") is None or c["execution_id"] in params["execution_ids"])]
        rest = [r for r in rows if after is None or r["host_uuid"] > after]
        page = rest[:self.page]
        more = len(rest) > len(page)
        return {"rows": [dict(r) for r in page], "has_more": more,
                "next_after": page[-1]["host_uuid"] if more else None, "version": 41}


class TodayHost:
    """The resident host: `select` answers {store, rows} whole and filtered `list` answers an array."""
    health = {"protocol_version": 1, "antigravity_interface": 1, "antigravity_operations": TODAY_OPS}

    def __init__(self, cards):
        self.cards, self.calls, self.answers = cards, [], []

    def call(self, method, **params):
        assert method == "antigravity"
        op = params.pop("operation")
        self.calls.append((op, dict(params)))
        if op == "select":
            answer = {"store": "store-1", "rows": [c for c in self.cards if c.get(params["by"]) == params["value"]]}
        else:
            assert op == "list"
            answer = [c for c in self.cards if c["socket"] == params["socket"]]
        self.answers.append(answer)
        return answer


def test_a_450_row_select_through_pages_returns_all_450_in_order():
    cards = [card(n) for n in range(450)]
    host = PagedHost(cards)
    rows = oc_agy.select(host, "program", PROGRAM)
    assert [r["execution_id"] for r in rows] == [c["execution_id"] for c in cards]
    assert host.calls == [("select", {"by": "program", "value": PROGRAM}),
                          ("select", {"by": "program", "value": PROGRAM, "after": cards[199]["host_uuid"]}),
                          ("select", {"by": "program", "value": PROGRAM, "after": cards[399]["host_uuid"]})]


def test_todays_select_is_one_unchanged_request_and_its_rows():
    cards = [card(n) for n in range(450)]
    host = TodayHost(cards)
    assert oc_agy.select(host, "program", PROGRAM) == host.answers[0]["rows"]
    assert host.calls == [("select", {"by": "program", "value": PROGRAM})]


def test_array_shaped_list_is_rejected_as_malformed():
    """Ledger CF-12: C1's temporary bare-array `list` transition branch is deleted; only `{rows, ...}` is accepted."""
    cards = [card(n) for n in range(5)]
    host = TodayHost(cards)
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.records(host, socket=SOCKET)
    assert raised.value.exit_code == oc_backend.EXIT_UNKNOWN
    assert host.calls == [("list", {"socket": SOCKET})]


def test_a_paged_list_returns_every_row_in_order():
    cards = [card(n) for n in range(450)]
    host = PagedHost(cards)
    assert oc_agy.records(host, socket=SOCKET) == cards
    assert [p.get("after") for _, p in host.calls] == [None, cards[199]["host_uuid"], cards[399]["host_uuid"]]


def test_sessions_on_socket_follows_the_pages_and_keeps_its_order():
    cards = [card(n) for n in range(450)]
    paged = PagedHost(cards)
    newest_first = sorted(cards, key=lambda c: c["created_at"], reverse=True)
    assert oc_agy.sessions_on_socket(SOCKET, host=paged) == newest_first
    assert len(paged.calls) == 3


def test_the_unfiltered_list_refusal_belongs_to_the_host():
    class RefusingHost:
        def __init__(self):
            self.calls = []

        def call(self, method, **params):
            self.calls.append((method, params))
            raise oc_backend.SeatError("A filter is required by the host", code="unfiltered_list")

    host = RefusingHost()
    with pytest.raises(oc_backend.SeatError):
        oc_agy.records(host)
    assert host.calls == [("antigravity", {"operation": "list"})]


@pytest.mark.parametrize("cursor", [None, "same"])
def test_a_page_that_does_not_advance_its_cursor_is_malformed_not_a_loop(cursor):
    class Stuck(PagedHost):
        def call(self, method, **params):
            self.calls.append(params)
            if len(self.calls) > 3:
                raise AssertionError("followed a page that did not advance")
            return {"rows": [card(len(self.calls))], "has_more": True, "next_after": cursor, "version": 1}
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.select(Stuck([]), "program", PROGRAM)
    assert raised.value.exit_code == oc_backend.EXIT_UNKNOWN


def test_a_managers_forks_are_read_across_pages():
    cards = [card(n) for n in range(450)]
    host = PagedHost(cards)
    assert len(oc_seat.live_manager_forks(host, MANAGER)) == 450
    assert [op for op, _ in host.calls] == ["select"] * 3


def test_every_direct_select_goes_through_oc_agy_select():
    """The done-when check of C1 (its grep over scripts/ for a direct oc_agy call of the select operation) finds
    nothing."""
    pattern = re.compile("oc_agy" + r"\.call\(.*" + '"select"')
    scripts = Path(__file__).resolve().parent
    found = [f"{path}:{n}" for path in scripts.rglob("*.py")
             for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
             if pattern.search(line)]
    assert found == []
