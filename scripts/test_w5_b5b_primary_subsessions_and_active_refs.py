"""W5-B.5b direct acceptance: concurrent primary sub-sessions, root authority and one active reference snapshot."""
from __future__ import annotations

from contextlib import contextmanager
import inspect
import json
import sqlite3

import pytest

from engine.meta import Meta, index
from engine.room import Room, _canon_ap
from engine.seats import Hold, Seats, handover, load, tenures
from engine.store import ReadSnapshot, Store, StoreError, Tx
from fixtures.w1_fixtures import T0, make_card1, make_meta_store


ROOT = "ses_root398"
SUB = "ses_sub398a"
OLD = "cc-00000000-0000-4000-8000-000000000397"
PAGE = "[ap:SUB398A]"
REQUIRED = ("prog_conductor_items", "meta_legs", "meta_sessions", "seats_tenures")


def seed(store, **changes):
    """Insert a full legal row through its owning module, with arbitrary explicit migration-test overrides."""
    row = {"scope": "", "role": "primary", "number": 398, "sub_ordinal": "", "title": "Fixture primary",
           "session": ROOT, "backend": "opencode", "state": "ended", "started_at": T0 - 100,
           "ended_at": T0 - 1, "ending": "ended", "source": "backfill", **changes}
    with store.write("seats") as tx:
        tx.execute(f"INSERT INTO seats_tenures({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                   tuple(row.values()))


def primary(seats, number=398, sid=ROOT, **changes):
    return tenures.bind(seats.store, seats.roles, scope="", role="primary", to=sid, number=number,
                        title=f"Manager-Session-{number:03d}", source="workflowy_adopted", now=T0, **changes)


def sub(seats, number=398, letter="a", sid=SUB, **changes):
    return seats.bind_sub_session(number, letter, to=sid, title=f"Manager-Session-{number:03d}-{letter}",
                                  now=T0, **changes)


def room_over(store):
    return Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


def test_migration_three_upgrades_step_two_preserving_all_columns_and_checks():
    with Store.memory() as store:
        store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA[:2])
        seed(store, role="inbox", number=17, title="Inbox-017", page="[ap:PAGE17]", dock_ap="[ap:DOCK17]",
             record_dock_uuid="record-17", successor_of=16, agent="fixture-agent", legacy_title="Original title",
             version=9, report_ap="[ap:REPORT17]", briefs_json='["A brief"]', authority="Fixture authority",
             entry_action="resume", human_present=1, model="fixture/model", variant="high")
        before = dict(store.read("SELECT * FROM seats_tenures")[0])
        tenures.ensure(store)
        assert dict(store.read("SELECT * FROM seats_tenures")[0]) == before
        assert len(before) == 26
        columns = {r["name"]: r for r in store.read("PRAGMA table_info(seats_tenures)")}
        assert columns["session"]["notnull"] == columns["backend"]["notnull"] == 0
        assert [columns[k]["pk"] for k in ("scope", "role", "number", "sub_ordinal")] == [1, 2, 3, 4]
        indexes = {r["name"]: r["sql"] for r in store.read(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='seats_tenures'")}
        assert "seats_tenures_open" not in indexes
        assert {"seats_tenures_open_single", "seats_tenures_session", "seats_tenures_page",
                "seats_tenures_scope_role"} <= indexes.keys()
        assert "number DESC, sub_ordinal DESC" in indexes["seats_tenures_scope_role"]
        assert store.read("SELECT value FROM seats_meta WHERE key='primary_ordinals_aligned_v1'")[0][0] == "1"
        for column, value in (("report_ap", "not an AP"), ("briefs_json", "{}"), ("dock_ap", "not an AP"),
                              ("entry_action", " "), ("human_present", 2), ("backend", "unknown"),
                              ("sub_ordinal", "AA"), ("number", 0), ("version", 0), ("state", "running")):
            with pytest.raises(sqlite3.IntegrityError), store.write("seats") as tx:
                tx.execute(f"UPDATE seats_tenures SET {column}=?", (value,))
        assert dict(store.read("SELECT * FROM seats_tenures")[0]) == before


@pytest.mark.parametrize("scope,role", [("program:[ap:PROG01]", "conductor"), ("", "inbox"), ("", "primary")])
def test_open_single_index_rejects_second_root_holder(scope, role):
    with Store.memory() as store:
        tenures.ensure(store)
        seed(store, scope=scope, role=role, number=1, state="open", ended_at=None, ending=None)
        with pytest.raises(sqlite3.IntegrityError):
            seed(store, scope=scope, role=role, number=2, state="open", ended_at=None, ending=None)
        assert len(store.read("SELECT * FROM seats_tenures")) == 1


def test_migration_three_preserves_program_and_primary_historical_letter_rows():
    with Store.memory() as store:
        store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA[:2])
        seed(store, scope="program:[ap:PROG01]", role="conductor", number=7, sub_ordinal="b")
        seed(store, number=381, sub_ordinal="a", title="Manager-Session-381-a")
        seed(store, number=381, title="Manager-Session-381", state="open", ended_at=None, ending=None)
        before = [dict(r) for r in store.read(
            "SELECT * FROM seats_tenures ORDER BY scope, role, number, sub_ordinal")]
        tenures.ensure(store)
        assert [dict(r) for r in store.read(
            "SELECT * FROM seats_tenures ORDER BY scope, role, number, sub_ordinal")] == before
        assert store.read("PRAGMA integrity_check")[0][0] == "ok"


def test_migration_three_failure_does_not_half_replace_step_two():
    with Store.memory() as store:
        store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA[:2])
        seed(store)
        before = [dict(r) for r in store.read("SELECT * FROM seats_tenures")]
        with store.write("seats") as tx:
            tx.execute("CREATE TABLE seats_tenures_new(planted TEXT)")
        schema_before = [tuple(r) for r in store.read("SELECT * FROM engine_schema")]
        with pytest.raises(sqlite3.OperationalError):
            tenures.ensure(store)
        assert [dict(r) for r in store.read("SELECT * FROM seats_tenures")] == before
        assert [tuple(r) for r in store.read("SELECT * FROM engine_schema")] == schema_before
        assert store.read("SELECT 1 FROM sqlite_master WHERE name='seats_tenures_open'")


@pytest.mark.parametrize("scope,role,letter,source,session,backend", [
    ("program:[ap:PROG01]", "conductor", "a", "workflowy_adopted", None, None),
    ("", "inbox", "a", "workflowy_adopted", None, None),
    ("", "primary", "", "workflowy_adopted", None, None),
    ("", "primary", "a", "backfill", None, None),
    ("", "primary", "a", "launch", None, None),
    ("", "primary", "a", "handover", None, None),
    ("", "primary", "a", "workflowy_adopted", ROOT, None),
    ("", "primary", "a", "workflowy_adopted", None, "opencode"),
])
def test_nullable_identity_check_is_strict(scope, role, letter, source, session, backend):
    with Store.memory() as store:
        tenures.ensure(store)
        with pytest.raises(sqlite3.IntegrityError):
            seed(store, scope=scope, role=role, sub_ordinal=letter, source=source, session=session, backend=backend)
        assert store.read("SELECT * FROM seats_tenures") == []


@pytest.mark.parametrize("fields", [
    {"scope": "program:[ap:PROG01]", "role": "conductor"},
    {"scope": "", "role": "inbox"},
    {"scope": "", "role": "primary", "title": "Manager-Session-398", "number": 398,
     "source": "workflowy_adopted"},
    {"scope": "", "role": "primary", "title": "Manager-Session-398-a", "number": 398,
     "sub_ordinal": "a", "source": "launch"},
])
def test_bind_none_is_refused_before_any_sql(fields):
    with Store.memory() as store:
        statements = []
        store.db.set_trace_callback(statements.append)
        with pytest.raises(ValueError, match="to is required"):
            tenures.bind(store, load(), to=None, **fields)
        assert statements == []


def test_concurrent_subsessions_coexist_without_count_cap_root_hijack_or_dummy_identity():
    with Store.memory() as store:
        seats = Seats(store)
        root = primary(seats)
        a = sub(seats)
        old = sub(seats, 397, "a", OLD)
        unattached = sub(seats, 398, "b", None)
        for letter in "cdefghijklmnopqrstuvwxyz":
            sub(seats, 398, letter, None)
        assert (a.number, old.number, unattached.session, unattached.backend) == (398, 397, None, None)
        assert seats.holder("primary") == root
        assert seats.holds("primary", ROOT).ok is True
        assert seats.holds("primary", SUB).ok is False
        assert seats.holds("primary", OLD).tenure is None
        assert Hold("", "primary", None, unattached, unattached).ok is False
        before = store.db.total_changes
        assert sub(seats) == a
        assert sub(seats, 398, "b", None) == unattached
        assert store.db.total_changes == before
        forward = primary(seats, 399, "ses_root399")
        assert forward.successor_of == 398
        assert not tenures.get(store, "", "primary", 398).open
        assert tenures.get(store, "", "primary", 397, sub_ordinal="a").open
        assert tenures.get(store, "", "primary", 398, sub_ordinal="b").open
        ended = seats.end_sub_session(398, "a", now=T0 + 3)
        assert (ended.state, ended.ended_at, ended.ending, ended.version) == ("ended", T0 + 3, "ended", 2)
        assert seats.holder("primary") == forward
        assert tenures.get(store, "", "primary", 398, sub_ordinal="b").open
        reopened = sub(seats)
        assert (reopened.state, reopened.ended_at, reopened.ending, reopened.version) == ("open", None, None, 3)
        with pytest.raises(tenures.TenureConflict):
            tenures.end(store, seats.roles, scope="", role="primary", number=398)
        ended_root = tenures.end(store, seats.roles, scope="", role="primary", number=399, now=T0 + 4)
        assert ended_root.sub_ordinal == "" and ended_root.ended_at == T0 + 4
        assert seats.holder("primary") is None
        assert all(r["state"] == "open" for r in store.read(
            "SELECT state FROM seats_tenures WHERE sub_ordinal != ''"))


def test_subsession_wrappers_use_keyword_scope_and_role_without_handover(monkeypatch):
    with Store.memory() as store:
        seats = Seats(store)
        original = handover.hand_over
        monkeypatch.setattr(handover, "hand_over", lambda *a, **k: pytest.fail("Sub-session used root handover"))
        assert sub(seats).sub_ordinal == "a"
        assert seats.end_sub_session(398, "a", now=T0).state == "ended"
        monkeypatch.setattr(handover, "hand_over", original)
        assert "sub_ordinal" not in inspect.signature(handover.hand_over).parameters
        assert "sub_ordinal" not in inspect.signature(tenures.hand_over).parameters
        assert "sub_ordinal" not in inspect.signature(Seats.hand_over).parameters
        with pytest.raises(ValueError, match="holder is read"):
            seats.hand_over("primary", to=None)
        with pytest.raises(ValueError):
            tenures.end(store, seats.roles, scope="", role="primary", sub_ordinal="a")


def test_same_dock_root_refresh_and_session_replacement_emit_one_atomic_event():
    with Store.memory() as store:
        seats = Seats(store)
        root = primary(seats, page="root-uuid", dock_ap="ROOT398", record_dock_uuid="root-uuid")
        sub(seats)
        before = store.db.total_changes
        assert primary(seats, page="root-uuid", dock_ap="ROOT398", record_dock_uuid="root-uuid") == root
        assert store.db.total_changes == before
        refreshed = primary(seats, page="root-new-uuid", dock_ap="ROOT398", record_dock_uuid="root-new-uuid")
        assert refreshed.version == 2 and refreshed.started_at == root.started_at
        assert store.events(kinds=("tenure.changed",)) == []
        replaced = primary(seats, sid=OLD, page="root-new-uuid", dock_ap="ROOT398",
                           record_dock_uuid="root-new-uuid")
        assert (replaced.version, replaced.started_at, replaced.backend) == (3, root.started_at, "claude")
        events = store.events(kinds=("tenure.changed",))
        assert len(events) == 1
        event = events[0]
        assert event["program"] is None and event["session"] == OLD and event["subject"] == "primary:398"
        body = event
        assert (body["action"], body["previous_session"], body["previous_backend"],
                body["number"], body["sub_ordinal"]) == ("session_replaced", ROOT, "opencode", 398, "")
        assert tenures.get(store, "", "primary", 398, sub_ordinal="a").open
        with pytest.raises(tenures.TenureConflict):
            primary(seats, 397, "ses_backward")
        with pytest.raises(tenures.TenureConflict):
            tenures.bind(store, seats.roles, scope="", role="primary", to=ROOT, title="Manager-Session-399",
                         source="workflowy_adopted")


def test_forward_root_adoption_can_advance_a_dock_without_inventing_a_new_session_id():
    with Store.memory() as store:
        seats = Seats(store)
        primary(seats)
        sub(seats)
        forward = primary(seats, 399, ROOT)
        assert forward.number == 399 and forward.successor_of == 398 and forward.session == ROOT
        assert tenures.get(store, "", "primary", 398).state == "ended"
        assert tenures.get(store, "", "primary", 398, sub_ordinal="a").open


def test_subsession_session_replacement_emits_only_for_changed_non_null_predecessor():
    with Store.memory() as store:
        seats = Seats(store)
        first = sub(seats, sid=None)
        attached = sub(seats)
        assert attached.started_at == first.started_at and attached.version == 2
        assert store.events(kinds=("tenure.changed",)) == []
        changed = sub(seats, sid=OLD)
        assert changed.backend == "claude" and changed.version == 3
        event = store.events(kinds=("tenure.changed",))[0]
        assert event["program"] is None and event["subject"] == "primary:398-a"
        assert event["previous_session"] == SUB and event["action"] == "session_replaced"
        assert event["sub_ordinal"] == "a"
        assert sub(seats, sid=OLD) == changed
        assert len(store.events(kinds=("tenure.changed",))) == 1


@pytest.mark.parametrize("letter", ["", "a"])
def test_session_replacement_rolls_back_if_immutable_event_cannot_commit(letter, monkeypatch):
    with Store.memory() as store:
        seats = Seats(store)
        before = sub(seats) if letter else primary(seats)

        def event_failed(*a, **k):
            raise StoreError("Planted immutable event failure")

        monkeypatch.setattr(Tx, "event", event_failed)
        with pytest.raises(StoreError, match="Planted immutable event failure"):
            if letter:
                sub(seats, sid=OLD)
            else:
                primary(seats, sid=OLD)
        assert tenures.get(store, "", "primary", 398, sub_ordinal=letter) == before
        assert store.events(kinds=("tenure.changed",)) == []


@pytest.mark.parametrize("title,expected", [
    ("Manager-Session-398", 398), (" [ap:ABC123] Manager-Session-0398 #wfy-ns", 398),
    ("manager-session-7", 7), ("Manager-Session-0000", None), ("Manager-Session-12345", None),
    ("Not Manager-Session-398", None), (None, None),
])
def test_primary_dock_ordinal_is_pure_and_bounded(title, expected):
    assert tenures._primary_dock_ordinal(title) == expected


def test_align_primary_ordinals_handles_swaps_duplicates_links_and_idempotent_seats_latch():
    with Store.memory() as store:
        store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA)
        for old, title, state, predecessor in (
                (1, "Manager-Session-002", "ended", 4), (2, "Manager-Session-001", "open", 1),
                (3, "Manager-Session-007", "ended", None), (4, "Manager-Session-007", "ended", 3),
                (5, "Manager-Session-001", "ended", 2), (7, "Unnumbered history", "ended", 4)):
            seed(store, number=old, title=title, state=state, successor_of=predecessor,
                 session=f"ses_history{old}")
        seed(store, number=12, sub_ordinal="a", title="Manager-Session-012-a", successor_of=4)
        seed(store, scope="program:[ap:PROG01]", role="conductor", number=1,
             title="Manager-Session-099", successor_of=4)
        schema_before = [tuple(r) for r in store.read("SELECT * FROM engine_schema")]
        statements = []
        store.db.set_trace_callback(statements.append)
        tenures.align_primary_ordinals(store)
        rows = [dict(r) for r in store.read("SELECT * FROM seats_tenures WHERE scope='' AND sub_ordinal=''")]
        by_session = {r["session"]: r for r in rows}
        assert (by_session["ses_history1"]["number"], by_session["ses_history2"]["number"],
                by_session["ses_history4"]["number"]) == (2, 1, 7)
        assert by_session["ses_history1"]["successor_of"] == 7
        assert by_session["ses_history2"]["successor_of"] == 2
        for loser in (3, 5):
            assert by_session[f"ses_history{loser}"]["number"] not in {1, 2, 3, 4, 5, 7, 12}
            assert by_session[f"ses_history{loser}"]["legacy_title"] == by_session[f"ses_history{loser}"]["title"]
        assert by_session["ses_history7"]["number"] not in {1, 2, 3, 4, 5, 7, 12}
        assert len({r["number"] for r in rows}) == len(rows)
        assert store.read("SELECT successor_of FROM seats_tenures WHERE sub_ordinal='a'")[0][0] == 7
        assert store.read("SELECT number, successor_of FROM seats_tenures WHERE scope != ''")[0][:] == (1, 4)
        assert [tuple(r) for r in store.read("SELECT * FROM engine_schema")] == schema_before
        assert not any("ENGINE_SCHEMA" in s.upper() and s.lstrip().upper().startswith(
            ("UPDATE", "INSERT", "DELETE", "REPLACE")) for s in statements)
        assert any("1000001" in s for s in statements), "The swap must use the temporary offset"
        changes = store.db.total_changes
        statements.clear()
        tenures.align_primary_ordinals(store)
        assert store.db.total_changes == changes
        assert not any(s.startswith("BEGIN") for s in statements)


def test_alignment_failure_rolls_back_both_remapping_and_latch():
    with Store.memory() as store:
        store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA)
        seed(store, number=1, title="Manager-Session-002")
        seed(store, number=2, title="Manager-Session-001")
        before = [dict(r) for r in store.read("SELECT * FROM seats_tenures")]
        with store.write("seats") as tx:
            tx.execute("CREATE TRIGGER seats_fail_alignment BEFORE INSERT ON seats_meta "
                       "BEGIN SELECT RAISE(ABORT, 'Planted latch failure'); END")
        with pytest.raises(sqlite3.IntegrityError, match="Planted latch failure"):
            tenures.align_primary_ordinals(store)
        assert [dict(r) for r in store.read("SELECT * FROM seats_tenures")] == before
        assert store.read("SELECT * FROM seats_meta") == []


def test_alignment_reserves_high_existing_keys_and_keeps_legacy_titles_and_dangling_links():
    with Store.memory() as store:
        store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA)
        seed(store, number=1, title="Manager-Session-341", session="ses_loser",
             legacy_title="Earlier preserved title", successor_of=999)
        seed(store, number=2, title="Manager-Session-341", session="ses_winner")
        seed(store, number=1_000_001, title="Unnumbered history", session="ses_high")
        tenures.align_primary_ordinals(store)
        winner = store.read("SELECT * FROM seats_tenures WHERE session='ses_winner'")[0]
        loser = store.read("SELECT * FROM seats_tenures WHERE session='ses_loser'")[0]
        assert winner["number"] == 341 and loser["number"] != 341
        assert loser["legacy_title"] == "Earlier preserved title" and loser["successor_of"] == 999
        assert store.read("SELECT number FROM seats_tenures WHERE session='ses_high'")[0][0] == 1_000_001


def test_duplicate_history_alignment_does_not_push_the_current_root_beyond_its_dock_sequence():
    with Store.memory() as store:
        store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA)
        seed(store, number=1, title="Manager-Session-398", session="ses_duplicate")
        seed(store, number=2, title="Manager-Session-398", state="open", session=ROOT)
        tenures.align_primary_ordinals(store)
        seats = Seats(store)
        assert primary(seats).number == 398
        assert primary(seats, 399, "ses_root399").successor_of == 398


def test_room_root_authority_me_and_subsession_addresses_use_real_meta_routes():
    cards = [make_card1(ROOT, lifetime_class="manager"),
             make_card1(SUB, lifetime_class="manager", socket=PAGE)]
    with make_meta_store(sessions=cards) as store:
        seats = Seats(store)
        root = primary(seats)
        sub(seats, page=PAGE, dock_ap=PAGE)
        with store.write("meta") as tx:
            index.put_leg(tx, {"socket": PAGE, "status": "running", "worker": SUB, "leg": 1, "updated_at": T0})
        room = room_over(store)
        assert room._standing_holder("primary")["session"] == ROOT
        assert room.holder("primary")["data"]["session"] == ROOT
        assert room.holds("primary", session=ROOT)["data"]["ok"] is True
        assert room.holds("primary", session=SUB)["data"]["ok"] is False
        assert room.me(env={"OPENCODE_SESSION_ID": ROOT})["data"]["address"] == "role:primary"
        me = room.me(env={"OPENCODE_SESSION_ID": SUB})["data"]
        assert me["address"] == f"socket:{PAGE}" and me["role"] != "primary"
        assert tenures.holder(store, seats.roles, "primary") == root
        for target in (SUB, f"session:{SUB}", PAGE):
            resolved = seats.resolve(target, meta=room.meta, index_only=True)
            assert resolved.status.value == "live" and resolved.session == SUB, resolved
            assert resolved.canonical != "role:primary"
            assert room.resolve(target, index_only=True)["data"]["session"] == SUB
        assert seats.resolve("role:primary", meta=room.meta).session == ROOT
        assert address_root_only(store, SUB, PAGE)
        tenures.end(store, seats.roles, scope="", role="primary")
        assert room.holder("primary")["data"]["session"] is None
        assert room.holds("primary", session=SUB)["data"]["ok"] is False


def address_root_only(store, sid, page):
    from engine.seats import address
    return address.tenure_of(store, sid) is None and address.tenure_of(store, page) is None and (
        address._tenure_of_session(store, sid) is None)


def test_root_handover_predecessor_lookup_cannot_tell_a_subsession(monkeypatch):
    with Store.memory() as store:
        seats = Seats(store)
        root = primary(seats)
        sub(seats)
        # Force the post-commit predecessor re-read, as with a concurrent handover between prepare and commit.
        real = tenures.hand_over

        def swapped(*args, **kwargs):
            primary(seats, 399, "ses_intermediate399")
            sub(seats, 399, "z", "ses_sub399z")
            return real(*args, **kwargs)

        told = []
        monkeypatch.setattr(tenures, "hand_over", swapped)
        monkeypatch.setattr(handover, "_tell", lambda seats, tenure, text, **kw: told.append(tenure))
        result = seats.hand_over("primary", to="ses_root400", number=400, title="Manager-Session-400",
                                 source="workflowy_adopted", dock_ap="ROOT400", record_dock_uuid="root-400",
                                 page="root-400", ending="adopted")
        assert result.predecessor.number == 399 and result.predecessor.sub_ordinal == ""
        assert told[0].session == "ses_intermediate399"
        assert result.tenure.dock_ap == "[ap:ROOT400]" and result.tenure.number == 400
        assert tenures.get(store, "", "primary", root.number, sub_ordinal="a").open
        assert tenures.get(store, "", "primary", 399, sub_ordinal="z").open


def test_room_tenures_pages_composite_history_without_skipping_newer_ended_rows():
    with make_meta_store() as store:
        seats = Seats(store)
        primary(seats)
        sub(seats, 397, "a", OLD)
        sub(seats)
        sub(seats, 398, "b", None)
        seats.end_sub_session(398, "b", now=T0 + 1)
        room = room_over(store)
        assert room.meta._read_seats_tenures(scope="", role="primary")[0]["state"] == "open"
        expected = [(398, "b"), (398, "a"), (398, ""), (397, "a")]
        for limit in (1, 2, 3):
            cursor, result = None, []
            while True:
                answer = room.tenures("primary", limit=limit, cursor=cursor)
                assert answer["error"] is None
                result.extend((r["number"], r["sub_ordinal"]) for r in answer["items"])
                if not answer["has_more"]:
                    break
                cursor = answer["next_cursor"]
            assert result == expected
        direct = room.meta._read_seats_tenures(scope="", role="primary", order_open_first=False)
        assert [(r["number"], r["sub_ordinal"]) for r in direct] == expected


def page(number=398, letter="a", state="open"):
    return {"id": f"{number:03d}-{letter}", "parent": f"{number:03d}", "state": state,
            "page": f"[ap:SUB{number}{letter.upper()}]", "uuid": f"sub-{number}-{letter}", "topic": "Fixture topic"}


def conversations(**entries):
    return {sid: {"id": sid, "numbers": [number], "active_at": 1} for sid, number in entries.items()}


def test_adopt_primary_runs_both_phases_and_persists_dock_metadata_even_when_root_unchanged():
    import oc_managers
    with Store.memory() as store:
        seats = Seats(store)
        newest = (398, {"name": "[ap:abc123] 🛰️ Manager-Session-398 #wfy-ns", "uuid": "root-uuid"})
        convs = conversations(**{ROOT: "398", SUB: "398-a", OLD: "397-a"})
        pages = [page(), page(397), page(398, "b")]
        root = oc_managers.adopt_primary(seats, reading=(newest, pages, convs))
        assert (root.number, root.dock_ap, root.page, root.record_dock_uuid) == (
            398, "[ap:ABC123]", "root-uuid", "root-uuid")
        assert tenures.get(store, "", "primary", 397, sub_ordinal="a").session == OLD
        assert tenures.get(store, "", "primary", 398, sub_ordinal="b").session is None
        updated = pages + [page(398, "c")]
        assert oc_managers.adopt_primary(seats, reading=(newest, updated, convs)) == root
        assert tenures.get(store, "", "primary", 398, sub_ordinal="c").open
        closed = [page(398, "a", "closed"), page(398, "b", "closed")]
        assert oc_managers.adopt_primary(seats, reading=(newest, closed, convs)) == root
        assert not tenures.get(store, "", "primary", 398, sub_ordinal="a").open
        assert not tenures.get(store, "", "primary", 398, sub_ordinal="b").open
        assert tenures.get(store, "", "primary", 397, sub_ordinal="a").open
        changes = store.db.total_changes
        oc_managers.adopt_primary(seats, reading=(newest, closed, convs))
        assert store.db.total_changes == changes


@pytest.mark.parametrize("newest", [None, (398, {"name": "Manager-Session-398"})])
def test_adopt_primary_without_root_conversation_still_reconciles_subpages(newest):
    import oc_managers
    with Store.memory() as store:
        seats = Seats(store)
        root = primary(seats)
        answer = oc_managers.adopt_primary(seats, reading=(newest, [page(397), page(398, "b")], {}))
        assert answer == root
        assert tenures.get(store, "", "primary", 397, sub_ordinal="a").session is None
        assert tenures.get(store, "", "primary", 398, sub_ordinal="b").open


def test_adopt_primary_reads_three_part_reading_when_not_supplied(monkeypatch):
    import oc_managers

    async def read_pages():
        return (398, {"name": "[ap:ROOT398] Manager-Session-398", "uuid": "root"}), [page()]

    monkeypatch.setattr(oc_managers, "read_pages", read_pages)
    monkeypatch.setattr(oc_managers, "read_conversations", lambda: (conversations(**{ROOT: "398"}), {}, []))
    with Store.memory() as store:
        seats = Seats(store)
        assert oc_managers.adopt_primary(seats).session == ROOT
        assert tenures.get(store, "", "primary", 398, sub_ordinal="a").session is None


def test_manager_state_passes_canonical_three_tuple_including_local_only(monkeypatch):
    import asyncio
    import oc_managers

    seen = []
    newest, pages, convs = (398, {"uuid": "root"}), [page()], conversations(**{ROOT: "398"})

    async def read_pages():
        return newest, pages

    def adopt(*, reading):
        seen.append(reading)
        return None

    monkeypatch.setattr(oc_managers, "read_pages", read_pages)
    monkeypatch.setattr(oc_managers, "read_conversations", lambda: (convs, {}, []))
    monkeypatch.setattr(oc_managers, "read_inbox_agent", lambda: None)
    monkeypatch.setattr(oc_managers, "read_standing", lambda: {})
    monkeypatch.setattr(oc_managers, "read_allocator", lambda: {})
    monkeypatch.setattr(oc_managers, "caller_identity", lambda *a, **k: {})
    monkeypatch.setattr(oc_managers, "elect_watch", lambda *a: None)
    monkeypatch.setattr(oc_managers, "adopt_primary", adopt)
    asyncio.run(oc_managers.manager_state(runtime=None))
    assert seen == [(newest, pages, convs)]
    seen.clear()
    asyncio.run(oc_managers.manager_state(runtime=None, local_only=True))
    assert seen == [(None, [], {})]


def reference_store(*, omit=None, path=None):
    """Static pre-P7 schema only: no result_execution_id column is available to probe or fall back to."""
    store = Store.open(path) if path is not None else Store.memory()
    tables = {
        "prog_conductor_items": ("prog", "session_id TEXT, socket_ap TEXT, status TEXT"),
        "meta_legs": ("meta", "socket TEXT, execution_id TEXT, worker TEXT, status TEXT"),
        "meta_sessions": ("meta", "id TEXT, socket TEXT"),
        "seats_tenures": ("seats", "session TEXT, state TEXT"),
    }
    for table, (owner, columns) in tables.items():
        if table != omit:
            store.schema(owner + ".references" + table.split("_", 1)[1].replace("_", ""), (
                f"CREATE TABLE {table} ({columns})",))
    return store


@pytest.mark.parametrize("raw,expected", [
    ("sock01", "[ap:SOCK01]"), (" [ap:sock01] ", "[ap:SOCK01]"), ("[AP:Ab12]", "[ap:AB12]"),
    ("A", None), ("[ap:]", None), ("not an AP", None), (None, None),
])
def test_active_reference_ap_normalization(raw, expected):
    assert _canon_ap(raw) == expected


@pytest.mark.parametrize("omit", [None, *REQUIRED])
def test_active_references_sql_and_required_table_check_are_meta_owned_on_one_snapshot(omit, monkeypatch):
    from engine.meta import references

    with reference_store(omit=omit) as store:
        snapshots, reads = [], []
        original_snapshot, original_read = store.read_snapshot, ReadSnapshot.read

        @contextmanager
        def snapshot():
            with original_snapshot() as snap:
                snapshots.append(snap)
                yield snap

        def read(snap, sql, *args, **kwargs):
            reads.append((snap, inspect.currentframe().f_back.f_globals["__name__"]))
            return original_read(snap, sql, *args, **kwargs)

        monkeypatch.setattr(store, "read_snapshot", snapshot)
        monkeypatch.setattr(ReadSnapshot, "read", read)
        answer = room_over(store).active_session_references()
        assert len(snapshots) == 1 and reads
        assert all(snap is snapshots[0] and owner == references.__name__ for snap, owner in reads)
        assert not any(table in inspect.getsource(Room.active_session_references) for table in REQUIRED)
        assert answer["data"] == {"sessions": [], "by_source": {
            "conductor_items": [], "open_legs": [], "open_tenures": []}}
        if omit is None:
            assert answer["error"] is None and answer["coverage"] == {"store": "ok"}
        else:
            assert answer["error"] == {
                "code": "unknown_coverage", "message": f"missing required tables: {omit}"}
            assert answer["coverage"] == {"store": "silent"}
            assert answer["stale"] == [f"missing tables: {omit}", "store: silent"]


def test_active_references_unions_every_source_canonical_sockets_and_excludes_closed_or_null():
    with reference_store() as store:
        with store.write("prog") as tx:
            tx.execute("INSERT INTO prog_conductor_items VALUES ('ses_ci', ' ci01 ', 'open')")
            tx.execute("INSERT INTO prog_conductor_items VALUES ('ses_shared', '[ap:SHARED]', 'open')")
            tx.execute("INSERT INTO prog_conductor_items VALUES ('ses_closed_ci', '[ap:CLOSED]', 'closed')")
        with store.write("meta") as tx:
            for socket, execution, worker, status in (
                    ("[ap:LEG01]", "ses_exec", "ses_worker", "running"),
                    ("partial01", None, "ses_partial", "partial"),
                    ("[AP:SHARED]", "ses_shared", None, "dispatched"),
                    ("[ap:CLOSED]", "ses_closed_leg", None, "done")):
                tx.execute("INSERT INTO meta_legs VALUES (?, ?, ?, ?)", (socket, execution, worker, status))
            for sid, socket in (("ses_ci_join", "[ap:CI01]"), ("ses_leg_join", "[ap:LEG01]"),
                                ("ses_partial_join", "[ap:PARTIAL01]"), ("ses_both_join", "[ap:SHARED]"),
                                ("ses_unrelated", "[ap:CLOSED]")):
                tx.execute("INSERT INTO meta_sessions VALUES (?, ?)", (sid, socket))
        with store.write("seats") as tx:
            for sid, state in (("ses_root", "open"), ("ses_shared", "open"), (None, "open"),
                               ("", "open"), ("ses_ended", "ended")):
                tx.execute("INSERT INTO seats_tenures VALUES (?, ?)", (sid, state))
        statements, snapshots = [], []
        original = store.read_snapshot

        @contextmanager
        def snapshot():
            snapshots.append(1)
            with original() as snap:
                yield snap

        store.read_snapshot = snapshot
        store.db.set_trace_callback(statements.append)
        answer = room_over(store).active_session_references()
        expected = {"conductor_items": ["ses_both_join", "ses_ci", "ses_ci_join", "ses_shared"],
                    "open_legs": ["ses_both_join", "ses_exec", "ses_leg_join", "ses_partial",
                                  "ses_partial_join", "ses_shared", "ses_worker"],
                    "open_tenures": ["ses_root", "ses_shared"]}
        assert answer["error"] is None and answer["coverage"] == {"store": "ok"}
        assert answer["data"]["by_source"] == expected
        assert answer["data"]["sessions"] == sorted(set().union(*map(set, expected.values())))
        assert snapshots == [1]
        assert not any("PRAGMA" in s.upper() for s in statements)
        assert not any(s.lstrip().upper().startswith(
            ("CREATE", "ALTER", "DROP", "INSERT", "UPDATE", "DELETE", "BEGIN IMMEDIATE")) for s in statements)


def test_active_references_chunks_socket_join_at_five_hundred():
    with reference_store() as store:
        with store.write("prog") as tx:
            for n in range(1001):
                tx.execute("INSERT INTO prog_conductor_items VALUES (NULL, ?, 'open')", (f"S{n:04d}",))
        with store.write("meta") as tx:
            for n in range(1001):
                tx.execute("INSERT INTO meta_sessions VALUES (?, ?)", (f"ses_join{n:04d}", f"[ap:S{n:04d}]"))
        statements = []
        store.db.set_trace_callback(statements.append)
        answer = room_over(store).active_session_references()
        assert len(answer["data"]["sessions"]) == 1001
        assert len([s for s in statements if s.startswith("SELECT id, socket FROM meta_sessions WHERE")]) == 3


def test_active_references_read_only_wal_snapshot_excludes_a_concurrent_commit(tmp_path, monkeypatch):
    path = tmp_path / "engine.sqlite3"
    with reference_store(path=path) as writer:
        with writer.write("prog") as tx:
            tx.execute("INSERT INTO prog_conductor_items VALUES ('ses_before', NULL, 'open')")
        with Store.reader(path) as reader:
            original = ReadSnapshot.read
            wrote = []

            def interleaved(snapshot, sql, *args, **kwargs):
                rows = original(snapshot, sql, *args, **kwargs)
                if "FROM prog_conductor_items WHERE" in sql and not wrote:
                    with writer.write("seats") as tx:
                        tx.execute("INSERT INTO seats_tenures VALUES ('ses_later_commit', 'open')")
                    wrote.append(True)
                return rows

            monkeypatch.setattr(ReadSnapshot, "read", interleaved)
            answer = room_over(reader).active_session_references()
            assert wrote and answer["error"] is None
            assert answer["data"]["sessions"] == ["ses_before"]
            assert room_over(reader).active_session_references()["data"]["sessions"] == [
                "ses_before", "ses_later_commit"]


def test_active_references_empty_invalid_sockets_and_no_unneeded_join():
    with reference_store() as store:
        room = room_over(store)
        empty = room.active_session_references()
        assert empty["error"] is None and empty["data"]["sessions"] == []
        with store.write("prog") as tx:
            tx.execute("INSERT INTO prog_conductor_items VALUES ('ses_direct', 'not an AP', 'open')")
        with store.write("meta") as tx:
            tx.execute("INSERT INTO meta_legs VALUES ('x', '', NULL, 'running')")
        statements = []
        store.db.set_trace_callback(statements.append)
        assert room.active_session_references()["data"]["sessions"] == ["ses_direct"]
        assert not any("SELECT id, socket FROM meta_sessions" in s for s in statements)


@pytest.mark.parametrize("table", REQUIRED)
def test_active_references_fail_closed_for_each_missing_table(table):
    with reference_store(omit=table) as store:
        answer = room_over(store).active_session_references()
        assert answer["error"]["code"] == "unknown_coverage"
        assert table in answer["error"]["message"] and answer["coverage"]["store"] == "silent"
        assert answer["data"] == {"sessions": [], "by_source": {
            "conductor_items": [], "open_legs": [], "open_tenures": []}}
        assert answer["stale"]


@pytest.mark.parametrize("table", REQUIRED)
def test_active_references_fail_closed_for_each_unreadable_table(table, monkeypatch):
    with reference_store() as store:
        original = ReadSnapshot.read

        def unreadable(snapshot, sql, *args, **kwargs):
            if table in sql and "sqlite_master" not in sql:
                raise StoreError(f"Planted unreadable table: {table}")
            return original(snapshot, sql, *args, **kwargs)

        # The sessions query needs a socket to join, otherwise an empty source does not read that table.
        with store.write("prog") as tx:
            tx.execute("INSERT INTO prog_conductor_items VALUES ('ses_ci', 'SOCK01', 'open')")
        monkeypatch.setattr(ReadSnapshot, "read", unreadable)
        answer = room_over(store).active_session_references()
        assert answer["error"]["code"] == "unknown_coverage"
        assert answer["coverage"]["store"] == "silent"
        assert answer["data"].get("sessions") is None


@pytest.mark.parametrize("table", REQUIRED)
def test_active_references_malformed_static_schema_does_not_fall_back(table):
    with reference_store(omit=table) as store:
        owner = table.split("_", 1)[0]
        store.schema(owner + ".planted", (f"CREATE TABLE {table}(planted TEXT)",))
        if table != "prog_conductor_items":
            with store.write("prog") as tx:
                tx.execute("INSERT INTO prog_conductor_items VALUES ('ses_ci', 'SOCK01', 'open')")
        answer = room_over(store).active_session_references()
        assert answer["error"]["code"] == "unknown_coverage"
        assert answer["coverage"]["store"] == "silent"


def test_active_references_cli_dispatch_presentation_json_and_unknown_exit(monkeypatch, capsys):
    import oc_room
    with reference_store() as store:
        with store.write("seats") as tx:
            tx.execute("INSERT INTO seats_tenures VALUES ('ses_active', 'open')")
        room = room_over(store)
        args = oc_room.parser().parse_args(["active-refs", "--json"])
        assert oc_room.dispatch(room, args) == room.active_session_references()
        text = oc_room.present(room.active_session_references(), "active-refs")
        assert "active refs · 1 session(s)" in text and "open tenures 1" in text
        assert "session:ses_active" in text and "as of " in text
    store = reference_store()
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_tenures VALUES ('ses_cli', 'open')")
    monkeypatch.setattr(oc_room.Room, "open", lambda: room_over(store))
    assert oc_room.main(["active-refs", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["sessions"] == ["ses_cli"]
    broken = reference_store(omit="meta_legs")
    monkeypatch.setattr(oc_room.Room, "open", lambda: room_over(broken))
    assert oc_room.main(["active-refs", "--json"]) == 5
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "unknown_coverage"
