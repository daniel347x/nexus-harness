"""Immutable W1-F3 rev 2 §9.1, P7: actual App follower over an isolated Room.

RoomRig and CardFixtureHost are the established SQLite and host transport
harnesses. Every session, context payload and event used here is created locally.
No Room, ClaudeList or ClaudeFacade behavior under acceptance is substituted.
"""
import scratch_settings  # noqa: F401 -- isolate the Library before importing the App

from copy import deepcopy
import inspect
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "transcription-pane")]

from claude_live import ClaudeList, _card_to_record
from claude_reader import ReaderError
from engine.meta import _lifecycle, index
from fixtures.w1_fixtures import T0, make_card1
from test_w1e_guard7_and_cards import RoomRig, execution
from test_card_map import claude_record, neon_record


@pytest.fixture
def rig(tmp_path, monkeypatch):
    harness = RoomRig(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.close()


def context(backend, tokens=12345):
    return {"state": "measured", "generation": 1, "occupancy_tokens": tokens,
            "window_tokens": 200000, "measured_at": T0, "model": "fixture model",
            "message_id": "message-1", "source": "neon_host" if backend == "antigravity" else "claude_host",
            "reason": None, "planning_reference": {"tokens": 150000},
            "advisory": {"target_fraction": .8, "fraction_used": tokens / 150000}}


def put_manager(rig, sid, backend, *, generation=1, ctx=True, running=False, conductor=False):
    labels = {"kind": "conductor" if conductor else "manager", "manager_session": "[ap:MGR001]",
              "prompt_drift": "override skipped, worker-only marker"}
    card = make_card1(
        sid, generation=generation, lifetime_class="conductor" if conductor else "manager",
        role="conductor" if conductor else "Manager", labels=labels,
        phase="running" if running else "done", program="[ap:PROG01]" if conductor else None)
    card.update(account={"label": "work", "identity": "u@x", "epoch": 3},
                display={"cwd": "/fixture/project", "actual_model": "fixture model",
                         "actual_effort": "high", "workflowy_ready": True})
    if ctx:
        card["context"] = context(backend)
    row = {"id": sid, "backend": backend, "role": "conductor" if conductor else "Manager",
           "kind": labels["kind"], "program": "[ap:PROG01]" if conductor else None,
           "created": rig.now - 10, "recency": rig.now, "updated_at": rig.now,
           "tracked": 1, "busy": int(running), "facts": {"card1": card, "labels": labels, "metadata": labels}}
    with rig.writer.write("meta") as tx:
        index.put_sessions(tx, [_lifecycle(row, now=rig.now)])
    return card


def rewrite(rig, sid, card, *, event):
    row = index.session(rig.writer, sid)
    row["facts"]["card1"] = deepcopy(card)
    row.update(recency=rig.now, updated_at=rig.now, busy=int(card["turn"]["state"] == "in_progress"))
    with rig.writer.write("meta") as tx:
        index.put_sessions(tx, [_lifecycle(row, prior=row, now=rig.now)])
        tx.event(event, session=sid, at=rig.now)


def assert_context_surfaces(facade, listing, sid, ctx):
    record = listing.rows[sid]
    public = listing.snapshot.rows[sid]
    readout = facade._host_context_readout(record, record["generation"])
    if isinstance(ctx, dict) and ctx.get("state") == "measured":
        assert public.get("lastContext") == {
            "tokens": ctx["occupancy_tokens"], "window": ctx["window_tokens"], "at": ctx["measured_at"]}
        assert readout["state"] == "measured" and readout["occupancy_tokens"] == ctx["occupancy_tokens"]
        for key in ("window_tokens", "measured_at", "model", "message_id", "source",
                    "planning_reference", "advisory"):
            assert readout.get(key) == ctx.get(key)
    else:
        assert public.get("lastContext") is None
        assert readout["state"] == "unknown" and readout["occupancy_tokens"] is None


def test_post_fill_new_manager_birth_claude_and_neon(rig, monkeypatch):
    """§6.6.4: a Room event after the initial fill must not hide a spawned Manager."""
    facade, host = rig.facade()
    listing = facade.claude_list
    listing.follow()
    assert listing.snapshot is not None
    initial = listing.snapshot.version
    def forbidden(*args, **kwargs):
        pytest.fail("A known post-fill Manager required a refill or exact lookup")
    monkeypatch.setattr(listing, "_fill", forbidden)
    monkeypatch.setattr(listing, "lookup", forbidden)
    ids = []
    for n, backend in enumerate(("claude", "antigravity"), 800):
        sid = execution(backend, n)
        ids.append(sid)
        card = put_manager(rig, sid, backend)
        native = claude_record(n) if backend == "claude" else neon_record(n)
        native.update(execution_id=sid, native_uuid=sid[3:] if backend == "claude" else sid[4:],
                      host_uuid=sid[4:] if backend == "antigravity" else None)
        native["labels"] = dict(card["labels"])
        if backend == "claude":
            host.put_claude(native)
        else:
            host.put_neon(native)
        rig.event(sid, program=None)
    host.calls.clear()
    listing.follow()
    changed = listing.answer("Manager", since=initial)
    assert set(ids) <= {row["executionId"] for row in changed["sessions"]}
    for sid in ids:
        row = listing.answer("Manager", execution=sid)["sessions"][0]
        record = listing.rows[sid]
        assert row["generation"] == record["generation"] == 1
        assert row.get("managerSession") == "[ap:MGR001]"
        assert record["account"] == {"label": "work", "identity": "u@x", "epoch": 3}
        assert "config_dir" not in record["account"]
        for key, value in {"cwd": "/fixture/project", "actual_model": "fixture model",
                           "actual_effort": "high", "workflowy_ready": True}.items():
            assert record[key] == value
        assert record["prompt_drift"] == ["override skipped", "worker-only marker"]
        assert record["context"] == context("antigravity" if sid.startswith("agy-") else "claude")
        # This is the registration predicate used by m.js and app.js; the real
        # server identity check is also exercised after the card map is synced.
        assert row["role"] == "Manager" and row["generation"] >= 1 and row.get("targetRef")
        listing.watch_card(sid)
    listing.follow()
    for sid in ids:
        row = listing.answer("Manager", execution=sid)["sessions"][0]
        facade._manager_identity(row["targetRef"], sid, 1)
    assert not [(method, params) for method, params in host.calls
                if (method == "changes" and params.get("fields") == "summary")
                or (method == "antigravity" and params.get("operation") == "changes")]

    for sid in ids:
        item = rig.room().session(sid, index_only=True)["data"]
        stale = deepcopy(listing.rows[sid])
        stale.update(generation=0, account={}, context=None, actual_model="old model", prompt_drift=None)
        merged = listing._merge_room_host(item, stale)
        assert merged["generation"] == 1 and merged["account"] == item["account"]
        assert merged["context"] == item["context"] and merged["actual_model"] == item["display"]["actual_model"]
    failed_sid = execution("claude", 899)
    failed_card = put_manager(rig, failed_sid, "claude", generation=0, ctx=False)
    failed_card["process"]["state"] = "absent"
    failed_card["faults"] = [{"code": "launch_failed", "detail": {"has_run_dir": False}}]
    rewrite(rig, failed_sid, failed_card, event="seat.started")
    failed = rig.room().session(failed_sid, index_only=True)["data"]
    assert ClaudeList._room_to_record(failed)["generation"] == 0
    with pytest.raises(ReaderError):
        facade._manager_identity("x" * 32, failed_sid, 0, recovery=True)
    # No generation-based lookup fallback may be installed in answer().
    source = inspect.getsource(ClaudeList.answer)
    assert "generation < 1" not in source


def test_single_carrier_context_gauges_midturn_compaction_and_pruned_unknown(rig, monkeypatch):
    """§6.6.4: both API payload builders update from the same carrier on every event."""
    ids = [execution("claude", 910), execution("antigravity", 911)]
    cards = {sid: put_manager(rig, sid, backend, running=True)
             for sid, backend in zip(ids, ("claude", "antigravity"))}
    facade, host = rig.facade()
    listing = facade.claude_list
    listing.follow()
    def forbidden(*args, **kwargs):
        pytest.fail("Context display attempted a refill, host summary poll or private transcript scan")
    monkeypatch.setattr(listing, "_fill", forbidden)
    monkeypatch.setattr(facade.history, "context_readout_for_uuid", forbidden)
    if hasattr(facade, "_host_context_windows"):
        monkeypatch.setattr(facade, "_host_context_windows", forbidden)
    # The exact card projection must displace every stale context field in base.
    for sid, card in cards.items():
        projected = _card_to_record(card, {"generation": 1, "context": {"ok": True, "occupancy": 999},
                                          "last_completed_model_call": {"generation": 1, "usage": {"input_tokens": 999}},
                                          "context_windows": {"fixture model": 999}})
        assert projected["context"] == card["context"]
        assert "last_completed_model_call" not in projected and "context_windows" not in projected
        assert_context_surfaces(facade, listing, sid, card["context"])
    host.calls.clear()
    for event in ("session.context", "seat.ended"):
        for sid, card in cards.items():
            rig.now += 1
            card["context"]["occupancy_tokens"] += 1000
            card["context"]["measured_at"] = rig.now
            if event == "seat.ended":
                card["turn"]["state"], card["episode"]["state"] = "idle", "closed"
            rewrite(rig, sid, card, event=event)
        listing.follow()
        for sid, card in cards.items():
            assert_context_surfaces(facade, listing, sid, card["context"])
    rig.now += 1
    neon = cards[ids[1]]
    neon["context"].update(state="unknown", occupancy_tokens=None, measured_at=None,
                           message_id=None, reason="context epoch advanced")
    neon["context"]["advisory"]["fraction_used"] = None
    rewrite(rig, ids[1], neon, event="session.context")
    listing.follow()
    assert_context_surfaces(facade, listing, ids[1], neon["context"])
    for sid, card in cards.items():
        card.pop("context", None)
        rewrite(rig, sid, card, event="seat.ended")
    listing.follow()
    for sid in ids:
        assert_context_surfaces(facade, listing, sid, None)
    assert not [(method, params) for method, params in host.calls
                if (method == "changes" and params.get("fields") == "summary")
                or (method == "antigravity" and params.get("operation") == "changes")]
