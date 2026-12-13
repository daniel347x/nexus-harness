"""W5-B.8 additive canonical Room interfaces for the running, peek and wake cutover."""
from copy import deepcopy

import pytest

from engine.meta import index
from engine.meta.views import session_model
from engine.room import Room
from fixtures.w1_fixtures import T0, make_card1, make_meta_store


@pytest.mark.parametrize(("raw", "expected"), [
    (None, None), ({}, None), ("gpt-6.1-sol", {"id": "gpt-6.1-sol", "provider": None, "variant": None}),
    ("openai/gpt-6.1-sol#xhigh", {"id": "gpt-6.1-sol", "provider": "openai", "variant": "xhigh"}),
    ({"id": "gpt-6.1-sol", "providerID": "openai", "variant": "high"},
     {"id": "gpt-6.1-sol", "provider": "openai", "variant": "high"}),
    ({"id": "gpt-6.1-sol", "provider": "openai"},
     {"id": "gpt-6.1-sol", "provider": "openai", "variant": None}),
])
def test_typed_session_model_projects_only_present_facts(raw, expected):
    before = deepcopy(raw)
    assert session_model(raw) == expected
    assert raw == before


def test_provider_pages_keep_exact_order_and_literal_prefix(tmp_path):
    cards = [make_card1(f"ses_w5b8_{n:02d}") for n in range(25)]
    with make_meta_store(sessions=cards) as store:
        with store.write("meta") as tx:
            rows = index.sessions(store)
            for n, row in enumerate(rows):
                row["recency"] = T0 + n
                row["facts"] = {**row["facts"],
                                "model": {"id": "gpt-6.1-sol" if n % 2 else "other",
                                          "providerID": "OpenAI" if n % 2 else "other"},
                                "agent": "fixture agent"}
            index.put_sessions(tx, rows)
        room = Room.over(store, clock=lambda: T0)
        actual, cursor = [], None
        while True:
            answer = room.sessions(provider="OPENAI", prefix="ses_w5b8_", limit=3, cursor=cursor)
            assert answer["ok"] and not answer["error"]
            for row in answer["items"]:
                assert row["provider"] == "OpenAI" and row["agent"] == "fixture agent"
                assert row["model"] == {"id": "gpt-6.1-sol", "provider": "OpenAI", "variant": None}
                actual.append(row["id"])
            if not answer["has_more"]:
                assert answer["next_cursor"] is None
                break
            cursor = answer["next_cursor"]
        expected = [row["id"] for row in sorted(rows, key=lambda row: (row["recency"], row["id"]), reverse=True)
                    if row["facts"]["model"]["providerID"] == "OpenAI"]
        assert actual == expected
        assert room.sessions(provider="missing")["items"] == []
        assert room.sessions(prefix="ses_w5b8_", provider=3)["error"]["code"] == "invalid_argument"


@pytest.mark.parametrize("literal", ["ses_", "ses_%", "ses_\\", "ses_%_\\"])
def test_sql_prefix_escapes_wildcards_without_changing_the_keyset(literal):
    with make_meta_store() as store:
        ids = [literal + "one", literal + "two", "sesXwildcard", "ses_anything"]
        with store.write("meta") as tx:
            index.put_sessions(tx, [{"id": sid, "backend": "opencode", "created": T0 + n}
                                    for n, sid in enumerate(dict.fromkeys(ids))])
        statements = []
        store.db.set_trace_callback(statements.append)
        found = index.sessions(store, prefix=literal, limit=1)
        rest = index.sessions(store, prefix=literal, cursor=index.session_cursor(found[-1]))
        actual = [r["id"] for r in [*found, *rest]]
        assert actual == [sid for sid in reversed(list(dict.fromkeys(ids))) if sid.startswith(literal)]
        assert any("LIKE " in sql and " ESCAPE " in sql for sql in statements)


def test_turns_expose_normalized_tool_states_without_bodies(monkeypatch):
    import oc_claude_view
    sid = "ses_w5b8_turns"
    messages = [{"id": "msg_tool", "role": "assistant", "time": {"created": int(T0 * 1000)},
                 "content": [{"type": "tool", "name": "shell", "state": {"status": "running", "output": "large"}},
                             {"type": "tool", "name": "read", "state": {"status": "completed"}}]}]
    monkeypatch.setattr(oc_claude_view, "conversation", lambda *a, **kw: {
        "messages": messages, "copy": "live", "label": "fixture", "notes": []})
    with make_meta_store() as store:
        answer = Room.over(store, clock=lambda: T0).turns(sid, last=1)
        assert not answer["error"]
        row = answer["items"][0]
        assert row["tool_states"] == [{"name": "shell", "state": "running"}, {"name": "read", "state": "completed"}]
        assert "tools" not in row and "text" not in row


def test_cli_forwards_provider_and_prefix():
    import oc_room
    parser = oc_room.parser()
    args = parser.parse_args(["sessions", "--provider", "openai", "--prefix", "ses_a_", "--json"])
    seen = {}
    class FakeRoom:
        def sessions(self, **kwargs):
            seen.update(kwargs)
            return {"ok": True}
    oc_room.dispatch(FakeRoom(), args)
    assert seen["provider"] == "openai" and seen["prefix"] == "ses_a_"
