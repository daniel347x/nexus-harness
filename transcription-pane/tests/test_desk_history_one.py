"""One additive id branch, preserving window reads and the existing transport policy."""
import json

import pytest
from test_desk_history import pane, request, Runner, owner  # noqa: F401
import desk_history


def test_id_route_reads_only_the_selected_ruling_and_keeps_its_own_cache(pane):
    code, headers, payload = request(pane, "/api/desk/history?id=dr-20270115-004")
    assert code == 200 and headers["Cache-Control"] == "no-store"
    assert payload["since"] == "one" and payload["id"] == "DR-20270115-004" and payload["count"] == 1
    assert [r["id"] for r in payload["rulings"]] == ["DR-20270115-004"]
    assert pane.desk_history.runner.calls[0][0][-2:] == ["--id", "DR-20270115-004"]
    assert request(pane, "/api/desk/history?id=DR-20270115-004")[2]["cacheHit"] is True
    assert request(pane, "/api/desk/history?id=DR-20270115-003")[2]["cacheHit"] is False
    assert request(pane, "/api/desk/history?id=DR-20270115-004&refresh=1")[2]["cacheHit"] is False
    assert len(pane.desk_history.runner.calls) == 3


@pytest.mark.parametrize("query", ["id=no", "id=DR-20270115-004&id=DR-20270115-003",
                                      "id=DR-20270115-004&since=all", "id=../../file"])
def test_id_query_uses_the_existing_query_contract(pane, query):
    assert request(pane, "/api/desk/history?" + query)[0] == 400
    assert pane.desk_history.runner.calls == []


def test_one_missing_ruling_is_a_successful_empty_read():
    code, payload = owner(Runner((0, json.dumps({"rulings": [], "unreadable": []}), ""))).history(id="DR-20271231-1000")
    assert code == 200 and payload["id"] == "DR-20271231-1000" and payload["rulings"] == []
