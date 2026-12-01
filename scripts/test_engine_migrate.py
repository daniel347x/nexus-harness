"""The migration of today's registries into the engine store (spec [ap:D0GOY0] §11.4, §19.1): every tenure is numbered
by the page title Dan sees (Allocator-056…058, Inbox-012…036), the inbox's queue moves whole (an allocator's notice
answered to the role, never a page), and the apply is idempotent — a second run changes nothing, and a plan with a
problem writes nothing."""
from __future__ import annotations

import pytest

from engine.seats import clock, migrate, queue
from test_engine_seats import wired

A1 = "cc-a0000000-0000-0000-0000-000000000033"
A2 = "cc-a0000000-0000-0000-0000-000000000034"
A3 = "cc-a0000000-0000-0000-0000-000000000035"
I1 = "ses_inbox00000000012"
I2 = "ses_inbox00000000013"
I3 = "ses_inbox00000000036"

TITLES = {
    "[ap:M1W63X]": "Allocator-056",
    "[ap:GZEQFC]": "Allocator-057",
    "[ap:K6O3E8]": "Allocator-058",
    "[ap:2TVYY0]": "Inbox-012",
    "[ap:INBX13]": "Inbox-013",
    "[ap:INBX36]": "Inbox-036",
}


def allocator_state() -> dict:
    """The allocator registry as its state file holds it: three sessions, the last current with its wake times."""
    return {
        "current": A3,
        "sessions": {
            A1: {"page": "[ap:M1W63X]", "title": "Allocator-033", "started_at": 100.0, "agent": "quick-opus55-max"},
            A2: {"page": "[ap:GZEQFC]", "title": "Allocator-034", "started_at": 200.0},
            A3: {"page": "[ap:K6O3E8]", "title": "Allocator-035", "started_at": 300.0, "last_wake_at": 1_000.0,
                 "next_wake_at": 4_000.0},
        },
    }


def inbox_state() -> dict:
    """The inbox registry and queue: three sessions (one dormant), two held items, two batches, a window, findings."""
    return {
        "current": I3,
        "sessions": {
            I1: {"page": "[ap:2TVYY0]", "title": "Inbox-001", "started_at": 100.0},
            I2: {"page": "[ap:INBX13]", "title": "Inbox-013", "started_at": 200.0},
            I3: {"page": "[ap:INBX36]", "title": "Inbox-036", "started_at": 300.0},
        },
        "items": {
            "7": {"n": 7, "state": "held", "at": 900.0, "sender": "Seat allocator", "sender_kind": "allocator",
                  "reply": 'oc.sh steer "[ap:GZEQFC]"', "summary": "Top-up confirmed?"},
            "8": {"n": 8, "state": "held", "at": 950.0, "sender": "Conductor -001 of [ap:PROG01]",
                  "summary": "Two pages wait on the plan"},
        },
        "batches": {
            "B0139": {"id": "B0139", "role": "inbox", "state": "answered", "items": [5], "created_at": 800.0},
            "B0140": {"id": "B0140", "role": "inbox", "state": "composed", "items": [6], "created_at": 850.0,
                      "text": "📦 Batch B0140 · 1 item · Inbox-036"},
        },
        "next_item": 9,
        "next_batch": 141,
        "window": {"opened_at": 1_000.0, "every": 900.0, "why": "items waited without a window"},
        "findings": {"undisposed:1": {"at": 1_000.0}, "wake:1": {"at": 1_100.0}},
    }


def rows(store) -> dict:
    """Every seats table's rows, for an exact before-and-after comparison."""
    return {table: [dict(r) for r in store.read(f"SELECT * FROM {table} ORDER BY 1, 2")]
            for table in ("seats_tenures", "seats_items", "seats_batches", "seats_counters", "seats_findings",
                          "seats_duties")}


# ------------------------------------------------------------------ the plan

def test_the_plan_numbers_each_tenure_by_its_page_title_and_ends_each_one_at_its_successors_start():
    plan = migrate.plan(inbox_state(), allocator_state(), TITLES)
    assert plan.problems == []

    allocator = [t for t in plan.tenures if t["role"] == "allocator"]
    assert [(t["number"], t["title"], t["legacy_title"], t["page"], t["session"]) for t in allocator] == [
        (56, "Allocator-056", "Allocator-033", "[ap:M1W63X]", A1),
        (57, "Allocator-057", "Allocator-034", "[ap:GZEQFC]", A2),
        (58, "Allocator-058", "Allocator-035", "[ap:K6O3E8]", A3)]
    assert [(t["ended_at"], t["ending"]) for t in allocator] == [(200.0, "handover"), (300.0, "handover"),
                                                                 (None, None)]

    inbox = [t for t in plan.tenures if t["role"] == "inbox"]
    assert [(t["number"], t["legacy_title"], t["session"]) for t in inbox] == [
        (12, "Inbox-001", I1), (13, "Inbox-013", I2), (36, "Inbox-036", I3)]
    assert [(t["ended_at"], t["ending"]) for t in inbox] == [(200.0, "handover"), (300.0, "handover"), (None, None)]

    assert plan.next_numbers() == {"allocator": 59, "inbox": 37}
    assert "the next allocator is Allocator-059" in plan.notes
    assert "the next inbox is Inbox-037" in plan.notes


def test_the_plan_moves_the_inbox_queue_answering_an_allocators_notice_to_the_role():
    moved = migrate.plan(inbox_state(), allocator_state(), TITLES).queue
    assert moved["items"]["7"]["reply"] == "role:allocator"          # §12.2: never the old page route
    assert moved["items"]["8"]["sender"].startswith("Conductor")
    assert (moved["next_item"], moved["next_batch"]) == (9, 141)
    assert set(moved["batches"]) == {"B0139", "B0140"}
    assert moved["batches"]["B0139"]["state"] == "answered"
    assert len(moved["findings"]) == 2
    assert moved["window"]["due_at"] == 1_000.0 + 900.0


# ------------------------------------------------------------------ the apply

def test_apply_writes_the_migrated_seats_the_queue_the_window_and_the_allocators_wake():
    s, _ = wired()
    written = migrate.apply(s.store, migrate.plan(inbox_state(), allocator_state(), TITLES))
    assert written and all("already" not in line for line in written)

    assert (s.holder("allocator").title, s.holder("allocator").session) == ("Allocator-058", A3)
    assert (s.holder("inbox").title, s.holder("inbox").session) == ("Inbox-036", I3)

    held = queue.read(s.store, "inbox")
    assert (held["next_item"], held["next_batch"]) == (9, 141)
    assert held["items"]["7"]["reply"] == "role:allocator"
    assert set(held["batches"]) == {"B0139", "B0140"}
    assert len(held["findings"]) == 2
    assert held["window"]["due_at"] == 1_900.0                       # opened_at + every

    wake = clock.duty(s.store, "allocator", "wake")
    assert (wake["due_at"], wake["last_done_at"], wake["state"]) == (4_000.0, 1_000.0, "done")


def test_a_second_apply_changes_nothing_and_says_so():
    s, _ = wired()
    plan = migrate.plan(inbox_state(), allocator_state(), TITLES)
    migrate.apply(s.store, plan)
    before = rows(s.store)

    again = migrate.apply(s.store, plan)
    assert again and all("already" in line for line in again)
    assert rows(s.store) == before


def test_a_missing_title_is_a_problem_and_apply_writes_nothing():
    titles = dict(TITLES)
    del titles["[ap:GZEQFC]"]                              # Allocator-034's page title cannot be read
    plan = migrate.plan(inbox_state(), allocator_state(), titles)
    assert plan.problems and "Allocator-034" in plan.problems[0]

    s, _ = wired()
    with pytest.raises(ValueError, match="nothing written"):
        migrate.apply(s.store, plan)
    tables = [r["name"] for r in s.store.read("SELECT name FROM sqlite_master WHERE type='table'")]
    assert not [name for name in tables if name.startswith("seats_")]


def test_a_hand_over_after_the_migration_is_allocator_059():
    s, backend = wired()
    migrate.apply(s.store, migrate.plan(inbox_state(), allocator_state(), TITLES))

    next_holder = "cc-c0000000-0000-0000-0000-000000000059"
    got = s.hand_over("allocator", to=next_holder, page="[ap:K6O3E8]", now=5_000.0)
    assert got.title == "Allocator-059"
    assert s.holder("allocator").session == next_holder
    assert backend.sent[-1]["message"].startswith(
        "Standing seats writes: You are retired: Allocator-059 holds the allocator. End your turn.")


# ------------------------------------------------------------------ S-C: the watches and the rest of the state file

def watching_state() -> dict:
    """A copy of the inbox's state file as S-C finds it: watches open, rang and closed, the published log pages."""
    inbox = inbox_state()
    inbox["watches"] = {
        "C0LKAC": {"key": "C0LKAC", "program": "[ap:C0LKAC]", "target": A1, "state": "rang", "conductor": True,
                   "rings": 2, "rang_at": 2_400.0, "kind": "finished", "last_item": 8, "added_at": 1_000.0,
                   "by": "oc.sh quick", "session": I3, "mark": "7:u", "stop_signature": "x"},
        "92X9PY": {"key": "92X9PY", "program": "[ap:92X9PY]", "target": A2, "state": "open", "conductor": True,
                   "rings": 0, "added_at": 1_500.0, "by": "oc.sh launch", "session": I3, "waiter": {"pid": 9}},
        A3: {"key": A3, "program": None, "target": A3, "state": "closed", "added_at": 900.0, "closed_at": 950.0},
    }
    inbox["published"] = {"2026-11-30": {"[ap:INBX36]": "[ap:LOG330]"}}
    inbox["bells"] = {I3: {"pid": 77}}
    return inbox


def test_the_inbox_watches_move_into_the_switchboards_table_and_the_state_file_is_wholly_carried():
    from engine.switchboard import watches
    s, _ = wired()
    rows = watches.migrate_plan(watching_state())
    assert [(r["key"], r["state"]) for r in rows] == [("C0LKAC", "rang"), ("92X9PY", "open")]   # closed: not carried
    plan = migrate.plan(watching_state(), allocator_state(), TITLES)
    migrate.apply(s.store, plan)
    assert watches.migrate_apply(s.store, rows) == "watches: 1 open, 1 resting (rang), owner manager"
    rested, waiting = watches.find(s.store, "[ap:C0LKAC]"), watches.find(s.store, "[ap:92X9PY]")
    assert (rested["owner"], rested["state"], rested["target"], rested["last_item"]) == ("manager", "rang", A1, 8)
    assert rested["facts"] == {"migrated": True, "kind": "finished", "rang_at": 2_400.0}   # rests with its facts
    assert (waiting["state"], waiting["facts"], waiting["by"]) == ("open", None, "oc.sh launch")
    assert "waiter" not in waiting and "session" not in waiting   # the bell's own fields stay behind
    published = queue.read(s.store, "inbox")["findings"]["📜 2026-11-30"]
    assert published["pages"] == {"[ap:INBX36]": "[ap:LOG330]"}
    assert watches.migrate_apply(s.store, rows) == "watches: the store already holds 2: left as it is"
    # a migrated watch that rang rests: its program's same state never rings again
    assert watches.facts_changed(rested["facts"], {"state": "done", "kind": "quick", "result": "[ap:R]", "landed": "Result",
                                             "unreadable": False, "owed": []}) == []
    assert watches.facts_changed(rested["facts"], {"state": "halted", "kind": "quick", "question": "Which?",
                                             "unreadable": False, "owed": []}) == ["halt"]


def test_standing_migrate_apply_renames_both_state_files_on_copies(tmp_path, monkeypatch):
    import json
    import oc_standing
    from engine.store import Store
    inbox, allocator, titles = tmp_path / "inbox.json", tmp_path / "allocator.json", tmp_path / "titles.json"
    inbox.write_text(json.dumps(watching_state()), encoding="utf-8")
    allocator.write_text(json.dumps(allocator_state()), encoding="utf-8")
    titles.write_text(json.dumps(TITLES), encoding="utf-8")
    argv = ["migrate", "--inbox-state", str(inbox), "--allocator-state", str(allocator), "--titles", str(titles)]
    assert oc_standing.main(argv) == 0 and inbox.exists()                 # the plan writes nothing
    assert oc_standing.main(argv + ["--apply"]) == 0
    assert not inbox.exists() and (tmp_path / "inbox.json.migrated").exists()
    assert not allocator.exists() and (tmp_path / "allocator.json.migrated").exists()
    from engine.switchboard import watches
    assert [w["key"] for w in watches.live(Store.open())] == ["C0LKAC", "92X9PY"]
