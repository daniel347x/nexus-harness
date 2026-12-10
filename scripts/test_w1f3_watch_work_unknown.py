"""Immutable W1-F3 rev 2 §9.1, P4: observation faults never schedule destruction."""
from pathlib import Path
from types import SimpleNamespace

from engine.meta import Meta, closes
from engine.seats import watch
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
import session_card


P = "[ap:PROG01]"
IDS = ("cc-00000000-0000-4000-8000-000000000001",
       "agy-00000000-0000-4000-8000-000000000002", "ses_w1f3_unknown")


def test_work_unknown_never_forces_close_or_48h_kill_across_three_runtimes(monkeypatch):
    """§6.4.4: real watch queue judgment and Close.step, including old deadlines."""
    import oc_client
    interrupts = []
    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (interrupts.append(sid) or (200, {})))
    store = make_meta_store(programs=[{"handle": P, "kind": "full"}])
    try:
        for sid in IDS:
            for cls, status, program in (
                ("job", "done", P), ("job", "sealed", P), ("job", "running", P),
                ("manager", None, None), ("job", None, None),
            ):
                facts = {"class": cls, "program": program, "program_status": status, "version": 1,
                         "conductor": "ses_owner", "conductor_live": True, "held": False,
                         "boundary_at": T0 - 10, "frontend": "alive"}
                item = session_card.item(sid, 1, "work_unknown", raised_at=T0 - 3 * watch.DAY, detail=facts)
                default = watch.default_for(item, source="card", facts=facts)
                assert default["how"] in ("owner", "dan") and not default.get("force"), (sid, facts, default)
                if cls == "manager":
                    assert default == {"how": "dan"}
                n = watch.raise_item(store, item, source="card")
                assert watch.judge(store, {n: facts}, at=T0) == [n]
                entry = next(e for e in watch.indexed(store) if e["n"] == n)
                assert entry["judged"]["deadline"] is None
                assert watch.deadline(entry) is None
                words = watch._owner_words(
                    entry, {"to": "manager", "program": program, "session": "ses_owner"}, by="fixture")
                assert "room session" in words and "native status" in words
                assert "observation" in words.lower()
                assert not any(text in words for text in ("--force", "48 h", "48h", "oc_interrupt", "seat cancel"))
                watch.final_abort(SimpleNamespace(store=store), at=T0 + 100 * watch.DAY)
                assert interrupts == []
                watch.clear_item(store, item["key"], at=T0)
        assert "work_unknown" not in watch.FORCED
        assert "work_unknown" not in watch.OPENCODE_ITEMS
        assert "work_unknown" in watch.STUCK
        # An upgraded queue can still contain a previously persisted final deadline.
        old = session_card.item(IDS[-1], 2, "work_unknown", raised_at=T0 - 4 * watch.DAY,
                                detail={"class": "job"})
        n = watch.raise_item(store, old, source="program_core")
        from engine.seats import queue
        with queue.edit(store, watch.ROLE) as doc:
            doc["items"][str(n)]["judged"] = {"class": "job", "deadline": T0 - 1, "held": False, "at": T0}
        assert watch.final_abort(SimpleNamespace(store=store), at=T0 + watch.DAY) == []
        assert interrupts == []

        cards = []
        for sid in IDS:
            card = make_card1(sid, phase="done", program=P)
            card["process"]["witness"] = {"pid": 424242, "start_ticks": "123", "boot_id": "fixture"}
            card["work"]["coverage"] = "unknown"
            cards.append(card)
        seeded = make_meta_store(sessions=cards, programs=[{"handle": P, "kind": "full"}])
        try:
            meta = Meta(seeded, feeds={}, clock=lambda: T0)
            close = closes.Close(seeded, meta=meta, clock=lambda: T0)
            close.step(now=T0, host_health={}, read_watches=lambda: {})
            close.step(now=T0 + 100 * watch.DAY, host_health={}, read_watches=lambda: {})
            rows, _, _ = closes.list(seeded, limit=100)
            assert not [r for r in rows if r["mode"] == "final"]
            # This is a ban on automatic destruction, not on Dan's explicit operator force.
            assert session_card.may_close(cards[0], mode="forced")["ok"] is True
        finally:
            seeded.close()
        collector = Path(__file__).parent / "claude_headless/collector.py"
        text = collector.read_text(encoding="utf-8")
        assert "_FINAL_ITEM_EXACT" not in text and "work_unknown" not in text
    finally:
        store.close()
