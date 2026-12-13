"""WO-1 and WO-2 regression proofs for [ap:7P41CQ]; private SQLite and offline Workflowy only."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import sys

import pytest

import program_cards as pc
from engine.meta import index
from engine.prog.cards import CardsNotMigrated, CardsStore
from engine.prog.reports import ReportsStore
from engine.room import Room
from engine.store import ProgConflict, ProgInvalidRecord, ProgNotFound, Store
from fixtures.w1_fixtures import T0, mark_cutovers
from test_program_cards import Workflowy
from test_oc_html import world  # Reuse the maintained offline HTML door fixture, not a live CLI.

P = "[ap:ABC123]"
B = "[ap:DEF456]"
R = "[ap:RPT001]"
TABLES = ("prog_cards", "prog_owed", "prog_owed_owners", "engine_events")
WRITE_PREFIXES = ("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP", "REPLACE", "BEGIN IMMEDIATE")


def owed(identity="one", **fields):
    return dict(owed_id=identity, action_kind="action", text="Review the repair", owners=["dan"],
                state="open", urgency="batch", **fields)


def snapshot(store):
    """Compare complete rows, including event bodies and owner replacement, not just counts."""
    return {table: [tuple(row) for row in store.read(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in TABLES}


@pytest.fixture
def env(tmp_path, monkeypatch):
    with Store.open() as store:
        index.ensure(store)
        mark_cutovers(store)
        reports = ReportsStore(store)
        writer = CardsStore(store, clock=lambda: T0)
        writer.upsert_card(P, kind="full", purpose_text="Repair cards", progress_text="Before", updated_at=T0)
        writer.upsert_card(B, kind="full", purpose_text="Secondary program", progress_text="Before", updated_at=T0)
        cards = pc.ProgramCards(tmp_path / "cards", tmp_path / "locks", clock=lambda: T0 + 30, warn=lambda _: None)
        monkeypatch.setattr(pc, "_engine_store", lambda: store)
        yield store, writer, reports, cards


def pane():
    path = str(Path(__file__).resolve().parents[1] / "transcription-pane")
    if path not in sys.path:
        sys.path.insert(0, path)
    import pane_program_cards
    return pane_program_cards


def ids(card):
    return [item["id"] for item in (card.get("reports") or {}).get("items") or () if "id" in item]


def spy_write(monkeypatch, store):
    original, opened = store.write, []

    @contextmanager
    def write(module):
        opened.append(module)
        with original(module) as tx:
            yield tx

    monkeypatch.setattr(store, "write", write)
    return opened


def test_all_four_card_surfaces_project_secondary_reports_and_deduplicate(env):
    store, _, reports, cards = env
    reports.open_report(R, title="Shared report", home_program=P, brief_text="Both programs", now=T0)
    for program in (P, B):
        reports.add_link(R, program, link_kind="also_program")
    reports.add_link(R, "[ap:NOTCRD]", link_kind="human_page")
    assert ids(cards.load(P)) == ["RPT001"]
    assert ids(cards.load(B)) == ["RPT001"]
    all_cards = cards.all()
    assert ids(all_cards["ABC123"]) == ids(all_cards["DEF456"]) == ["RPT001"]
    pane_cards = pane()
    import app_room_hub
    hub = app_room_hub.AppRoomHub(store.path, cards=cards, interval=3600)
    prev_hub = app_room_hub._default_hub
    app_room_hub.set_hub(hub)
    try:
        assert hub._lap().status == "ready", hub.snapshot().reasons
        progress = pane_cards.progress(["ABC123", "DEF456"])
    finally:
        hub.stop()
        app_room_hub.set_hub(prev_hub)
    assert [item["id"] for item in progress["reports"]["ABC123"]] == ["RPT001"]
    assert [item["id"] for item in progress["reports"]["DEF456"]] == ["RPT001"]
    with Store.reader(store.path) as reader:
        room = Room.over(reader)
        for program in (P, B):
            assert [item["report_ap"] for item in pc.room_data(room.card(program))["reports"]] == [R]


def test_batched_report_index_accepts_no_home_and_ignores_other_link_kinds():
    rows = [
        {"report_ap": R, "home_program": P, "links": [
            {"target_ap": P, "link_kind": "also_program"}, {"target_ap": B, "link_kind": "also_program"},
            {"target_ap": "[ap:HUM001]", "link_kind": "human_page"},
            {"target_ap": "[ap:RES001]", "link_kind": "card_result"}]},
        {"report_ap": "[ap:RPT002]", "home_program": None,
         "links": [{"target_ap": B, "link_kind": "also_program"}]},
    ]
    indexed = pc.index_reports([*rows, rows[0]])
    assert set(indexed) == {P, B}
    assert [row["report_ap"] for row in indexed[P]] == [R]
    assert [row["report_ap"] for row in indexed[B]] == [R, "[ap:RPT002]"]


def test_html_open_also_land_and_secondary_done_card_mirror(world):
    from test_oc_html import QUICK, folder, landed, note, opened, run, write_page
    tree = world["tree"]
    other = tree.add("other-root", "[ap:OTHER1] ⚡ QUICK PROGRAM · Secondary #prog-root", "session", QUICK)
    # The maintained fake assigns the same Card AP on every birth. Use a distinct existing mirror for B.
    tree.add("other-card", "[ap:CARD02] 📇 Card · Secondary #prog-card", other)
    run(pc.ProgramCards().write(tree, "[ap:OTHER1]", by="launcher", purpose="Secondary program"))
    opened(world, also=["[ap:OTHER1]", "[ap:PROGAA]"])
    secondary = tree.nodes["other-card"]["note"]
    assert "RPT001" in secondary and "being written" in secondary
    write_page(world)
    world["clock"]["now"] += 60
    landed(world)
    secondary = tree.nodes["other-card"]["note"]
    assert "RPT001" in secondary and "being written" not in secondary
    assert (folder(world) / "index.html").is_file()
    result = run(pc.ProgramCards().write(
        tree, "[ap:OTHER1]", by="conductor", result="Both programs have their report.", state="done", report=R))
    assert result["result"]["state"] == "done"
    assert "HTML report → The design · [ap:RPT001]" in tree.nodes["other-card"]["note"]
    assert ids(pc.ProgramCards().load("OTHER1")) == ["RPT001"]
    assert ids(pc.ProgramCards().load("PROGAA")) == ["RPT001"]


@pytest.mark.parametrize("surface", ["room", "all", "progress"])
def test_sql_trace_is_read_only_zero_json_extract_and_exact_o1(env, monkeypatch, surface, record_property):
    store, writer, reports, cards = env
    pane_cards = pane()
    import app_room_hub
    observed, readers = [], []
    orig_reader = Store.reader

    def traced_reader(path=None, *, raise_on_stale=False):
        reader = orig_reader(store.path if path is None else path, raise_on_stale=raise_on_stale)
        reader.db.set_trace_callback(observed.append)
        readers.append(reader)
        return reader

    def open_traced():
        return Room.over(traced_reader(store.path))

    monkeypatch.setattr(Room, "open", staticmethod(open_traced))
    monkeypatch.setattr(Store, "reader", staticmethod(traced_reader))
    counts = []
    for n in (5, 50):
        cores = []
        for i in range(n):
            core, report = f"N{i:05d}", f"[ap:R{i:05d}]"
            program = f"[ap:{core}]"
            cores.append(core)
            if n == 50 and i < 5:
                continue
            writer.upsert_card(program, kind="full", progress_text="Ready", updated_at=T0)
            reports.open_report(report, title="Shared report", home_program=P, now=T0 + i)
            reports.add_link(report, program, link_kind="also_program")
            reports.add_link(report, P, link_kind="also_program")
        observed.clear()
        readers.clear()
        if surface == "room":
            room = open_traced()
            try:
                assert pc.room_data(room.card("[ap:N00000]"))["reports"][0]["report_ap"] == "[ap:R00000]"
            finally:
                room.store.close()
        elif surface == "all":
            assert len(cards.all(cores)) == n
        else:
            hub = app_room_hub.AppRoomHub(store.path, cards=cards, interval=3600)
            prev_hub = app_room_hub._default_hub
            app_room_hub.set_hub(hub)
            try:
                assert hub._lap().status == "ready", hub.snapshot().reasons
                assert len(pane_cards.progress(cores)["reports"]) == n
            finally:
                hub.stop()
                app_room_hub.set_hub(prev_hub)
        assert not [sql for sql in observed if sql.lstrip().upper().startswith(WRITE_PREFIXES)]
        assert not any("json_extract" in sql.lower() for sql in observed)
        counts.append(len(observed))
        assert readers
        for reader in readers:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                reader.db.execute("SELECT 1")
    assert counts[0] == counts[1] and counts[0] > 0
    record_property("sql_statement_counts_n5_n50", f"{surface}: {counts}")


@pytest.mark.parametrize("case", ["stale card", "stale owed", "missing close", "second owed conflict",
                                  "stale clear", "stale close"])
def test_program_card_conflicts_roll_back_complete_state_and_all_events(env, monkeypatch, case):
    store, writer, _, cards = env
    for identity in ("one", "two"):
        writer.put_owed(P, identity, action_kind="action", text="Original", owners=["dan"], now=T0)
    options = {"progress": "Must roll back"}
    error = ProgConflict
    if case == "stale card":
        options.update(expected_version=99, owed=[owed()])
    elif case == "stale owed":
        writer.put_owed(P, "one", action_kind="action", text="Concurrent change", owners=["manager"],
                        expected_version=1, now=T0 + 1)
        options["owed"] = [owed(version=1)]
    elif case == "missing close":
        options = dict(result="Not committed", state="done", no_report="No report needed",
                       owed_close=["missing"])
        error = ProgNotFound
    elif case == "second owed conflict":
        # Item one replaces owners and emits an event before item two fails.
        options["owed"] = [owed("one"), owed("two", version=99)]
    elif case == "stale clear":
        options["owed"] = []
    else:
        options["owed_close"] = [{"owed_id": "one", "version": 99}]
    before = snapshot(store)
    wf = Workflowy(quick=False)
    if case == "stale clear":
        # Move the observed Owed version after load / terrain, as a concurrent CLI could.
        call = wf.call

        async def concurrent(family, verb, params):
            reply = await call(family, verb, params)
            if verb == "scry":
                writer.put_owed(P, "one", action_kind="action", text="Concurrent change",
                                owners=["manager"], expected_version=1, now=T0 + 1)
                before.update(snapshot(store))
            return reply

        monkeypatch.setattr(wf, "call", concurrent)
    opened = spy_write(monkeypatch, store)
    with pytest.raises(error):
        asyncio.run(cards.write(wf, P, by="conductor", **options))
    assert snapshot(store) == before
    assert not [call for call in wf.calls if call[:2] in (
        ("node", "edit"), ("node", "move"), ("node", "export"), ("anchor", "point.capture"))]
    assert opened == (["prog", "prog"] if case == "stale clear" else ["prog"])


def test_combined_success_uses_one_transaction_before_mirror_and_none_across_http(env, monkeypatch):
    store, writer, _, cards = env
    writer.put_owed(P, "old", action_kind="review", text="Close this", owners=["manager"], now=T0)
    opened = spy_write(monkeypatch, store)
    wf = Workflowy(quick=False)
    call, mirror_counts = wf.call, []

    async def assert_no_transaction(family, verb, params):
        assert not store.db.in_transaction
        if (family, verb) == ("anchor", "point.capture"):
            mirror_counts.append(len(opened))
        return await call(family, verb, params)

    monkeypatch.setattr(wf, "call", assert_no_transaction)
    read_note = wf.read_note

    async def assert_no_read_transaction(handle):
        assert not store.db.in_transaction
        return await read_note(handle)

    monkeypatch.setattr(wf, "read_note", assert_no_read_transaction)
    result = asyncio.run(cards.write(wf, P, by="conductor", progress="Committed",
                                     owed=[owed("new")], owed_close=["old"]))
    assert mirror_counts == [1]
    assert opened == ["prog", "prog", "prog"]  # Combined commit, acknowledged Card AP, then rendered hash.
    assert result["progress"]["text"] == "Committed"
    rows = {row["owed_id"]: row for row in CardsStore.list_owed(store, program=P)}
    assert rows["new"]["owners"] == ["dan"] and rows["new"]["state"] == "open"
    assert rows["old"]["state"] == "done" and rows["old"]["owners"] == ["manager"]
    stored = CardsStore.get_card(store, P)
    assert stored["card_ap"] == "[ap:CARD01]" and len(stored["last_rendered_sha256"]) == 64


def test_explicit_clear_withdraws_open_rows_and_omission_preserves_them(env):
    store, writer, _, cards = env
    writer.put_owed(P, "one", action_kind="action", text="Open item", owners=["dan"], now=T0)
    writer.put_owed(P, "done", action_kind="review", text="Already closed", owners=["manager"],
                    state="done", now=T0)
    wf = Workflowy(quick=False)
    asyncio.run(cards.write(wf, P, by="conductor", progress="Keep Owed"))
    assert CardsStore.list_owed(store, program=P, state="open")[0]["version"] == 1
    asyncio.run(cards.write(wf, P, by="conductor", owed=[]))
    rows = {row["owed_id"]: row for row in CardsStore.list_owed(store, program=P)}
    assert rows["one"]["state"] == "withdrawn" and rows["one"]["version"] == 2
    assert rows["done"]["state"] == "done" and rows["done"]["version"] == 1


def test_halt_question_and_put_then_close_keep_existing_semantics(env):
    store, _, _, cards = env
    wf = Workflowy(quick=True)
    wf.root["note"] = '```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: halted\n  question: Try it now?\n```'
    halted = asyncio.run(cards.write(wf, P, by="conductor", result="Waiting", state="halted"))
    assert halted["owed"]["items"][0]["text"] == "answer — Try it now?"
    assert halted["owed"]["items"][0]["owners"] == ["dan"]
    asyncio.run(cards.write(wf, P, by="conductor", owed=[owed("new")], owed_close=["new"]))
    row = next(row for row in CardsStore.list_owed(store, program=P) if row["owed_id"] == "new")
    assert row["state"] == "done" and row["version"] == 2


@pytest.mark.parametrize("invalid", [
    {"kind": "invalid"}, {"purpose_rev": 0}, {"purpose_at": float("nan")},
    {"card_ap": "not an AP"}, {"seal_request": {}}, {"unknown_field": "No such field"},
    {"expected_version": True}, {"updated_at": float("inf")},
    {"owed_puts": [owed(), owed("two", version=1)]},  # version is not a store input field.
    {"owed_puts": [owed(), {"owed_id": "bad", "owners": ["dan"]}]},
    {"owed_puts": [{**owed(), "owners": ["unknown"]}]},
    {"owed_puts": [{**owed(), "expected_version": -1}]},
    {"owed_closes": [{"owed_id": "one"}, {"owed_id": ""}]},
    {"owed_closes": [{"owed_id": "one", "expected_version": "1"}]},
    {"clear_open_owed": [{"owed_id": "one"}]}, {"owed_puts": "not a list"},
])
def test_atomic_store_validates_every_input_before_begin(env, monkeypatch, invalid):
    store, writer, _, _ = env
    before = snapshot(store)
    opened = spy_write(monkeypatch, store)
    with pytest.raises(ProgInvalidRecord):
        writer.commit_card(P, **{"kind": "full", "progress_text": "Not committed", **invalid})
    assert opened == [] and snapshot(store) == before


def test_atomic_store_is_migration_gated_with_zero_transactions(monkeypatch):
    with Store.memory() as store:
        writer = CardsStore(store)
        opened = spy_write(monkeypatch, store)
        with pytest.raises(CardsNotMigrated):
            writer.commit_card(P, kind="full", owed_puts=[owed()])
        assert opened == [] and not store.read("SELECT * FROM prog_cards")


def test_unexpected_error_after_owner_replacement_rolls_back_everything(env, monkeypatch):
    store, writer, _, _ = env
    writer.put_owed(P, "one", action_kind="action", text="Original", owners=["manager"], now=T0)
    before = snapshot(store)
    original = writer._put_owed_tx

    def fail_after_put(*args):
        original(*args)
        raise RuntimeError("Injected failure after owner replacement")

    monkeypatch.setattr(writer, "_put_owed_tx", fail_after_put)
    with pytest.raises(RuntimeError, match="Injected failure"):
        writer.commit_card(P, kind="full", progress_text="Roll back", owed_puts=[owed()], updated_at=T0 + 1)
    assert snapshot(store) == before


def test_withdrawals_and_new_card_birth_roll_back_on_later_missing_close(env):
    store, writer, _, _ = env
    writer.put_owed(P, "one", action_kind="action", text="Still owed", owners=["dan"], now=T0)
    before = snapshot(store)
    with pytest.raises(ProgNotFound):
        writer.commit_card(P, kind="full", clear_open_owed=[{"owed_id": "one", "expected_version": 1}],
                           owed_puts=[owed("new")], owed_closes=[{"owed_id": "missing"}])
    assert snapshot(store) == before
    with pytest.raises(ProgNotFound):
        writer.commit_card("[ap:NEW001]", kind="full", purpose_text="Not born",
                           owed_puts=[owed()], owed_closes=[{"owed_id": "missing"}])
    assert snapshot(store) == before


def test_report_notification_cannot_resurrect_missing_sqlite_report(env):
    _, _, _, cards = env
    result = asyncio.run(cards.write(
        Workflowy(quick=False), P, by="oc.sh html", report_add={"id": "GHOST1", "name": "No row", "since": "10:00"}))
    assert result["reports"] is None
