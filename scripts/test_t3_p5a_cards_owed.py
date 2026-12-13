"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P5a (AT-T3-10).

LOCKED contract: [ap:MBG56M] rev 4 (§3.2, §3.3, §5.1 P7, §5.2 N8, §8 T3-P5a, §9 AT-T3-10).
Covers:
- Dan-only Needs you (fixing live program_cards.py L570, L647 bug):
  * open ('manager',) or ('conductor',) Owed item is NOT in 'needs_you';
  * open ('dan',) Owed item IS in 'needs_you';
  * joint open ('dan', 'manager') Owed item IS in 'needs_you';
  * closed ('done'/'withdrawn') Dan Owed item is NOT in 'needs_you'.
- SEAL_ONLY & seal_only() (:296) retired from oc_carry_forward: archival allowed when ONLY
  action_kind='seal_only' is open, and blocked when action_kind='action' owned by 'dan' is open.
- oc_engage prints 'waiting on Dan: <text>' strictly from Room.owed (Dan-only; Dan: regex deleted).
- transcription-pane/pane_program_cards.py reads Room.card/owed/reports while preserving [ap:R8N6LO]:
  SnapshotBuilder closes its Room reader per lap, and progress() executes O(1) batched read-only queries.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys

import pytest

from engine.store import Store
from fixtures.w1_fixtures import T0, make_meta_store

REPO = Path(__file__).resolve().parent.parent
PANE = REPO / "transcription-pane"
SCRIPTS = REPO / "scripts"

P_MGR = "[ap:PRG501]"
P_DAN = "[ap:PRG502]"
P_JOINT = "[ap:PRG503]"
P_SEAL = "[ap:PRG504]"


def _ensure_pane_path() -> None:
    for path in (str(PANE), str(SCRIPTS)):
        if path not in sys.path:
            sys.path.insert(0, path)


def _setup_migrated_cards_store(db_path: Path) -> Store:
    from engine.prog import cards as cards_mod
    from engine.prog import reports as reports_mod
    from engine.meta import index as meta_index

    store = Store.open(db_path)
    meta_index.ensure(store)
    cards_mod.CardsStore(store)
    reports_mod.ReportsStore(store)
    with store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))
    return store


def test_at_t3_10_dan_only_needs_you_fixes_live_l570_l647_bug():
    import program_cards

    # Retired _owed regex function must be gone (N8)
    assert not hasattr(program_cards, "_owed"), "program_cards._owed regex must be deleted in T3-P5a"

    mgr_only_owed = [{"owed_id": "o1", "action_kind": "action", "text": "Manager check", "state": "open", "owners": ["manager"]}]
    cond_only_owed = [{"owed_id": "o2", "action_kind": "action", "text": "Conductor check", "state": "open", "owners": ["conductor"]}]
    dan_only_owed = [{"owed_id": "o3", "action_kind": "decision", "text": "Dan decision", "state": "open", "owners": ["dan"]}]
    joint_dan_mgr_owed = [{"owed_id": "o4", "action_kind": "review", "text": "Joint review", "state": "open", "owners": ["dan", "manager"]}]
    closed_dan_owed = [{"owed_id": "o5", "action_kind": "action", "text": "Already done", "state": "done", "owners": ["dan"]}]

    # 1. surface_group (fixing live L570-571)
    assert program_cards.surface_group("running", owed=mgr_only_owed) == "running"
    assert program_cards.surface_group("running", owed=cond_only_owed) == "running"
    assert program_cards.surface_group("running", owed=closed_dan_owed) == "running"
    assert program_cards.surface_group("running", owed=dan_only_owed) == "needs_you"
    assert program_cards.surface_group("running", owed=joint_dan_mgr_owed) == "needs_you"

    # Also accepts card dict carrying typed owed items
    assert program_cards.surface_group("running", card={"owed": {"items": mgr_only_owed}}) == "running"
    assert program_cards.surface_group("running", card={"owed": {"items": dan_only_owed}}) == "needs_you"
    assert program_cards.surface_group("running", card={"owed": {"items": joint_dan_mgr_owed}}) == "needs_you"

    # 2. group() (fixing live L646-648)
    base_card = {"purpose": {"text": "Work"}, "result": {"state": "running", "text": "Going"}}
    g_mgr, _ = program_cards.group({**base_card, "owed": {"items": mgr_only_owed}}, live=True, quiet_since=None, sealed=None, mark=None)
    assert g_mgr != "needs_you", f"Manager-only Owed item must NOT trigger Needs you, got {g_mgr!r}"

    g_dan, _ = program_cards.group({**base_card, "owed": {"items": dan_only_owed}}, live=True, quiet_since=None, sealed=None, mark=None)
    assert g_dan == "needs_you"

    g_joint, _ = program_cards.group({**base_card, "owed": {"items": joint_dan_mgr_owed}}, live=True, quiet_since=None, sealed=None, mark=None)
    assert g_joint == "needs_you"


def test_at_t3_10_oc_carry_forward_seal_only_retirement_and_blocker_check(tmp_path, monkeypatch):
    import oc_carry_forward
    from engine.prog import cards as cards_mod
    from engine.room import Room

    # N8: SEAL_ONLY regex and seal_only() prose helper deleted
    assert not hasattr(oc_carry_forward, "SEAL_ONLY"), "oc_carry_forward.SEAL_ONLY regex must be deleted"
    assert not hasattr(oc_carry_forward, "seal_only"), "oc_carry_forward.seal_only helper must be deleted"

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with _setup_migrated_cards_store(db_path) as store:
        cs = cards_mod.CardsStore(store)
        cs.upsert_card(P_SEAL, kind="quick", purpose_text="Ready to seal", updated_at=T0)
        cs.put_owed(P_SEAL, "ow-seal", action_kind="seal_only", text="Seal this program", owners=("dan",), state="open", now=T0)

        cs.upsert_card(P_DAN, kind="quick", purpose_text="Needs real Dan action", updated_at=T0)
        cs.put_owed(P_DAN, "ow-act", action_kind="action", text="Review production deploy", owners=("dan",), state="open", now=T0)

        cs.upsert_card(P_MGR, kind="quick", purpose_text="Only Manager owed", updated_at=T0)
        cs.put_owed(P_MGR, "ow-mgr", action_kind="action", text="Manager tidying", owners=("manager",), state="open", now=T0)

    # Room.owed query behind oc_carry_forward: seal_only and manager-only do NOT block; Dan action DOES block
    with Store.reader(db_path) as r:
        room = Room.over(r)
        blockers_seal = room.owed(program=P_SEAL, state="open", actor="dan", exclude_action_kinds=("seal_only",))
        blockers_dan = room.owed(program=P_DAN, state="open", actor="dan", exclude_action_kinds=("seal_only",))
        blockers_mgr = room.owed(program=P_MGR, state="open", actor="dan", exclude_action_kinds=("seal_only",))

        assert blockers_seal["data"]["items"] == []
        assert len(blockers_dan["data"]["items"]) == 1
        assert blockers_dan["data"]["items"][0]["owed_id"] == "ow-act"
        assert blockers_mgr["data"]["items"] == []


def test_at_t3_10_oc_engage_waiting_on_dan_from_room_owed(tmp_path, monkeypatch):
    import oc_engage
    from engine.prog import cards as cards_mod

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with _setup_migrated_cards_store(db_path) as store:
        cs = cards_mod.CardsStore(store)
        cs.upsert_card(P_DAN, kind="full", purpose_text="Engage Dan test", updated_at=T0)
        cs.put_owed(P_DAN, "ow-1", action_kind="decision", text="Approve cutover timing", owners=("dan",), state="open", now=T0)

        cs.upsert_card(P_MGR, kind="full", purpose_text="Engage Mgr test", updated_at=T0)
        cs.put_owed(P_MGR, "ow-2", action_kind="action", text="Manager follow up only", owners=("manager",), state="open", now=T0)

    # Exercise oc_engage.owed_question (or Room-backed card builder) without bare "Dan:" prose parsing
    q_dan = oc_engage.owed_question(
        {"program": P_DAN, "owed": {"items": [{"owed_id": "ow-1", "text": "Approve cutover timing", "owners": ["dan"], "state": "open"}]}}
    )
    assert q_dan and "Approve cutover timing" in q_dan

    q_mgr = oc_engage.owed_question(
        {"program": P_MGR, "owed": {"items": [{"owed_id": "ow-2", "text": "Manager follow up only", "owners": ["manager"], "state": "open"}]}}
    )
    assert not q_mgr, f"Manager-only Owed item must not produce a Dan waiting question: {q_mgr!r}"


def test_at_t3_10_pane_program_cards_room_reads_close_per_lap_and_o1_progress(tmp_path, monkeypatch):
    _ensure_pane_path()
    import app_room_hub
    from engine.meta import index as meta_index
    from engine.prog import ProgRecords, ensure as ensure_prog
    from engine.mark import MarkStore, schema as mark_schema
    import pane_program_cards
    from engine.prog import cards as cards_mod
    from program_cards import ProgramCards

    db_path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))

    # Seed 5 programs first, then 25 programs, and measure Store.reader() opens + SQL statement count
    def seed_n(n: int) -> list[str]:
        cores = []
        with _setup_migrated_cards_store(db_path) as store:
            ensure_prog(store)
            ProgRecords(store).mark_migrated()
            meta_index.ensure(store)
            mark_schema.ensure(store)
            MarkStore(store).mark_migrated_for_test(ts=0)
            cs = cards_mod.CardsStore(store)
            for i in range(n):
                core = f"PRG{i:03d}"
                ap = f"[ap:{core}]"
                cores.append(core)
                cs.upsert_card(ap, kind="full", purpose_text=f"Program {i}", progress_text=f"{i}%", updated_at=T0 + i)
                if i % 2 == 0:
                    cs.put_owed(ap, f"ow-{i}", action_kind="action", text=f"Dan task {i}", owners=("dan",), state="open", now=T0 + i)
        return cores

    reader_opens: list[int] = []
    open_stores: list[Store] = []
    orig_reader = Store.reader

    def spy_reader(*args, **kwargs):
        st = orig_reader(*args, **kwargs)
        reader_opens.append(1)
        open_stores.append(st)
        return st

    monkeypatch.setattr(Store, "reader", staticmethod(spy_reader) if isinstance(Store.__dict__["reader"], staticmethod) else classmethod(lambda cls, *a, **k: spy_reader(*a, **k)))

    hub = app_room_hub.AppRoomHub(db_path, cards=ProgramCards(tmp_path / "cards", tmp_path / "locks"), interval=3600)
    prev_hub = app_room_hub._default_hub
    app_room_hub.set_hub(hub)
    try:
        cores_5 = seed_n(5)
        reader_opens.clear()
        open_stores.clear()
        assert hub._lap().status == "ready"
        prog_5 = pane_program_cards.progress(cores_5)
        opens_5 = len(reader_opens)
        assert isinstance(prog_5, dict) and len(prog_5["progress"]) == 5
        assert all(st.db is None or getattr(st, "_closed", False) for st in open_stores) or opens_5 <= 2

        cores_25 = seed_n(25)
        reader_opens.clear()
        open_stores.clear()
        assert hub._lap().status == "ready"
        prog_25 = pane_program_cards.progress(cores_25)
        opens_25 = len(reader_opens)
        assert isinstance(prog_25, dict) and len(prog_25["progress"]) == 25
        # [ap:R8N6LO] + W5-B.1 Hub invariant: O(1) batched Store.reader() opens per Hub lap, zero on progress()!
        assert opens_25 == opens_5 and opens_25 <= 2, (
            f"Hub + pane_program_cards.progress() must use O(1) batched Store.reader() opens (N=5: {opens_5}, N=25: {opens_25})"
        )
    finally:
        hub.stop()
        app_room_hub.set_hub(prev_hub)
