"""Integrated W5-B.8 running projections over real private Room evidence, with native readers forbidden."""
import asyncio

import pytest

import oc_running
import oc_running_accounts
from engine.room import Room
from engine.meta.rules import ViewEntries
from fixtures.w1_fixtures import T0, make_card1, make_meta_store

CC = "cc-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
AGY = "agy-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
OC = "ses_w5b8_active"
PARENT = "ses_w5b8_parent"


@pytest.mark.parametrize("fault", ["missing items", "missing continuation flag", "cyclic continuation"])
def test_running_inventory_never_promotes_an_incomplete_or_cyclic_drain(monkeypatch, fault):
    calls, closed = [], []
    class PagedRoom:
        store = type("StoreWitness", (), {"close": lambda self: closed.append(True)})()

        def sessions(self, **kwargs):
            calls.append(kwargs["cursor"])
            assert len(calls) <= 4, "a repeated Room cursor must end the drain as unknown"
            page = {"ok": True, "items": [], "coverage": {"store": "ok", "index": "ok"},
                    "has_more": False, "next_cursor": None}
            if fault == "missing items":
                del page["items"]
            elif fault == "missing continuation flag":
                del page["has_more"]
            else:
                page.update(has_more=True, next_cursor=("page a" if len(calls) % 2 else "page b"))
            return page

    monkeypatch.setattr(Room, "open", lambda: PagedRoom())
    answer = asyncio.run(oc_running.collect_running())
    assert "running sessions UNKNOWN" in answer["error"]
    assert "active" not in answer and "sessions" not in answer
    assert closed == [True]
    assert len(calls) == (3 if fault == "cyclic continuation" else 1)


def test_room_running_inventory_keeps_typed_facts_and_only_exact_ancestry(monkeypatch):
    rows = []
    for sid, phase, kind, parent, provider in [
        (OC, "running", "helper", PARENT, "openai"),
        (CC, "waiting", "seat", None, "anthropic"),
        (AGY, "recovering", "seat", None, "antigravity"),
        (PARENT, "done", "manager", None, "openai"),
        ("ses_unrelated_history", "done", "seat", None, "openai"),
    ]:
        card = make_card1(sid, phase=phase, parent=parent, labels={"kind": kind})
        rows.append({"id": sid, "parent": parent, "kind": kind, "title": "Room title",
                     "created": T0 - 10, "recency": T0,
                     "facts": {"card1": card, "agent": "manager" if kind == "manager" else "build",
                               "model": {"id": "gpt-6.1-sol", "providerID": provider, "variant": "xhigh"}}})
    store = make_meta_store(sessions=rows)
    room = Room.over(store, clock=lambda: T0)
    monkeypatch.setattr(Room, "open", lambda: room)
    monkeypatch.setattr(oc_running, "proxy_states", lambda: {"observation": {"coverage": "fixture"}})
    def forbidden(*args, **kwargs):
        raise AssertionError("native session readers are not running authority")
    import oc_client
    import oc_claude_view
    monkeypatch.setattr(oc_client, "oc_get", forbidden)
    monkeypatch.setattr(oc_client, "oc_list", forbidden)
    monkeypatch.setattr(oc_client, "oc_running_shells", forbidden)
    monkeypatch.setattr(oc_claude_view, "host_record", forbidden)
    monkeypatch.setattr(oc_claude_view, "inventory", forbidden)
    answer = asyncio.run(oc_running.collect_running())
    assert not answer.get("error"), answer
    assert set(answer["active"]) == {OC, CC, AGY}
    assert {row["id"] for row in answer["sessions"]} == {OC, CC, AGY, PARENT}
    native = answer["inventory"].by_id[OC]
    assert native["agent"] == "build"
    assert native["model"] == {"id": "gpt-6.1-sol", "providerID": "openai", "variant": "xhigh"}
    assert native["_room"]["model"]["provider"] == "openai"
    assert answer["inventory"].owners.owner(OC).identity == PARENT
    assert answer["active"][CC] == {"type": "bg-wait"}


def test_running_account_custody_uses_the_session_not_global_defaults(monkeypatch):
    rows = [
        {"id": CC, "backend": "claude", "account": {"label": "kept Claude"}},
        {"id": AGY, "backend": "antigravity", "account": {"label": "kept Neon"}},
        {"id": OC, "backend": "opencode", "provider": "openai",
         "model": {"id": "gpt-6.1-sol", "provider": "openai", "variant": "xhigh"},
         "created": T0 - 10, "recency": T0, "agent": None, "role": "IMPL.code",
         "context": {"state": "measured", "occupancy_tokens": 999}},
    ]
    monkeypatch.setattr(oc_running_accounts, "claude_default_label", lambda: "new work")
    context = {"chatgpt_active": "active ChatGPT", "plan_labels": {"neon": "new Neon"}}
    result = oc_running_accounts.build_running_json(ViewEntries(rows), {row["id"]: {} for row in rows},
                                                    context=context, now_ms=123)
    by_id = {row["sid"]: row for row in result["sessions"]}
    assert by_id[CC]["pool"] == "claude:kept Claude"
    assert by_id[AGY]["pool"] == "neon:kept Neon"
    assert by_id[OC]["pool"] == "chatgpt:active ChatGPT" and by_id[OC]["follows_active"]
    assert by_id[OC]["started_at"] == int((T0 - 10) * 1000)
    assert by_id[OC]["recency"] == T0
    assert by_id[OC]["seat_role"] == "IMPL.code"
    assert by_id[OC]["agent"] is None
    assert "last_call_at" not in by_id[OC] and "context_tokens" not in by_id[OC]
    assert result["claude_default_for_new_work"] == "new work"
    rows[0]["account"] = None
    rows[1]["account"] = None
    assert oc_running_accounts.session_pool(rows[0]) == (None, False)
    assert oc_running_accounts.session_pool(rows[1], plan_labels={"neon": "new Neon"}) == (None, False)


def test_admission_keeps_its_signature_and_uses_the_shared_room_envelope(monkeypatch):
    from engine.switchboard import admission
    import oc_allocator_loop
    seen = []
    async def envelope():
        return {"status": "ok", "sessions": [], "notes": [], "error": None}
    monkeypatch.setattr(oc_running, "running_envelope", envelope)
    monkeypatch.setattr(oc_allocator_loop, "room_execution",
                        lambda *, attribution: seen.append(attribution) or {"status": "ok"})
    def observe(programs, execution, state):
        assert programs["programs"][0]["ladders"]["implementers"]["roles"] == ["IMPL.code"]
        state["programs"]["[ap:W5B8]"] = {"observed_lines": 2}
    monkeypatch.setattr(oc_allocator_loop, "observe", observe)
    assert admission._running("[ap:W5B8]", ["IMPL.code"]) == 2
    assert len(seen) == 1 and seen[0]["status"] == "ok"
