"""End audit 2, F1 (WorkOrder [ap:V2FQPR]): the watch's default judgment reads Program Core's derived program state, the
indexed ``ProgramView.status`` (lifecycle, pause, card verdict, open work), never the raw ``meta_programs.status``
column. Every case runs real Meta and the real hand-in (``items.sync`` / ``items.judge`` → ``watch.judge``); none seeds
the raw column with the answer, and each first asserts what the real view reads."""
from __future__ import annotations

from engine.meta import Meta, index, items
from engine.seats import queue, watch
from test_engine_meta_waits import (CARD_EDIT, FULL_NOTE, P, ROOT_EDIT, T0, build, card, pause_block, quick_note,
                                    session)
from test_watch_items import item

J = "cc-33333333-0000-0000-0000-000000000003"   # a job of the program P
CLOSE = {"how": "close", "force": True}         # P3 §4.6: a job of a done or sealed program, forced where refused
OWNER = {"how": "owner"}


def admitted(meta, at: float) -> int:
    """A job of P carrying an open work_unknown item, admitted as the host-card intake admits one."""
    with meta.store.write("meta") as tx:
        index.put_sessions(tx, [{"id": J, "backend": "claude", "program": P, "facts": {"class": "job"},
                                 "created": at, "updated_at": at}])
    return watch.raise_item(meta.store, item("work_unknown", subject=J, at=at, detail={"program": P}), source="card")


def default(meta, n: int) -> dict:
    return queue.read(meta.store, "watch")["items"][str(n)]["default"]


def test_a_done_full_programs_job_item_reads_close():
    meta, _, _ = build(FULL_NOTE, card("done"))
    assert meta.step(T0)["errors"] == []
    assert meta.program(P).status == "done" and index.program(meta.store, P).get("status") is None
    n = admitted(meta, T0)
    items.judge(meta, T0 + 1)
    assert default(meta, n) == CLOSE


def test_a_sealed_full_programs_job_item_reads_close():
    meta, feeds, _ = build(FULL_NOTE, card("halted"))
    feeds["records"].seals[P] = {"core": "PROG01", "outcome": "completed", "sealed_at": T0 * 1000, "at": T0 * 1000,
                                 "seal": "[ap:SEAL01]", "by": "oc_seal"}
    assert meta.step(T0)["errors"] == []
    assert meta.program(P).status == "sealed" and index.program(meta.store, P).get("status") is None
    n = admitted(meta, T0)
    items.judge(meta, T0 + 1)
    assert default(meta, n) == CLOSE


def test_a_paused_quick_program_over_a_raw_done_reads_owner():
    meta, _, _ = build(quick_note("done", None) + pause_block(at=T0 + 30), card("done"))
    assert meta.step(T0 + 60)["errors"] == []
    assert meta.program(P).status == "paused" and index.program(meta.store, P)["status"] == "done"
    n = admitted(meta, T0)
    items.judge(meta, T0 + 61)
    assert default(meta, n) == OWNER


def test_the_default_follows_a_card_update_then_a_pause():
    meta, f, _ = build(FULL_NOTE, card("halted"))
    assert meta.step(T0)["errors"] == []
    n = admitted(meta, T0)
    assert meta.step(T0 + 5)["errors"] == []                         # the keeper's pass: intake, then the hand-in
    assert meta.program(P).status == "halted" and default(meta, n) == OWNER
    f["records"].cards[P] = card("done", at=T0 + 10)                  # the card makes the full program done
    f["journal"].append(dict(CARD_EDIT))
    assert meta.step(T0 + 10)["errors"] == []
    assert meta.program(P).status == "done" and index.program(meta.store, P).get("status") is None
    assert default(meta, n) == CLOSE
    f["records"].roots[P]["note"] = FULL_NOTE + pause_block(at=T0 + 20)   # Dan pauses it
    f["journal"].append(dict(ROOT_EDIT))
    assert meta.step(T0 + 20)["errors"] == []
    assert meta.program(P).status == "paused" and default(meta, n) == OWNER


def test_new_open_work_takes_a_done_program_away_from_close():
    meta, f, _ = build(FULL_NOTE, card("done"))
    assert meta.step(T0)["errors"] == []
    n = admitted(meta, T0)
    assert meta.step(T0 + 5)["errors"] == []
    assert meta.program(P).status == "done" and default(meta, n) == CLOSE
    f["claude"].put(session(busy=True, recency=T0 + 9))               # its Conductor works again
    assert meta.step(T0 + 10)["errors"] == []
    assert meta.program(P).status == "running" and default(meta, n) == OWNER


def test_an_unreadable_program_state_is_never_done(monkeypatch):
    meta, _, _ = build(quick_note("done", None), card("done"))
    assert meta.step(T0)["errors"] == []
    n = admitted(meta, T0)

    def unreadable(self, handle, **kw):
        raise OSError("the program's records cannot be read")

    monkeypatch.setattr(Meta, "program", unreadable)
    items.judge(meta, T0 + 1)
    assert index.program(meta.store, P)["status"] == "done" and default(meta, n) == OWNER
