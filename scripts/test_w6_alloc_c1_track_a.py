"""W6-Alloc Chain 1 Track 1a regression proofs: WO-4, WO-5, WO-8, WO-9, WO-10 and WO-11 on ``7d8bb843``.

Every proof drives the production writer and reader on a real on-disk SQLite store; nothing simulates the behavior
under test. Fixture tables that another module owns (``meta_*``, ``seats_tenures``) are created through that module's
own schema, so a shape this track does not own is never redefined here. The one exception is the deliberate pre-W6
store of ``WO-9``: its cutover state is the point of the test, so its two W1-F2 tables are created exactly as W1 shipped
them and ``imported_w6_at`` is left NULL.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
import sqlite3

import pytest

NOW = 1797000000.0
P, Q, R = "[ap:PROG01]", "[ap:PROG02]", "[ap:PROG03]"
CONDUCTOR = "ses_conductor_live"
STRANGER = "ses_other_session"

# W1-F2's two tables, byte-identical to what the live store carried before the W6 cutover.
OLD_DDL = (
    """CREATE TABLE alloc_program_policy (
    program TEXT PRIMARY KEY CHECK(program LIKE '[ap:%]'),
    state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','paused','stopped','halted')),
    closed_families TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(closed_families)),
    role_seats TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(role_seats)),
    extra_seats TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(extra_seats)),
    line_summary TEXT, lines_cap INTEGER CHECK(lines_cap IS NULL OR lines_cap >= 0),
    source TEXT NOT NULL CHECK(source IN ('allocator_loop','allocator_seat','manager','dan','seed')),
    updated_by TEXT NOT NULL, updated_at REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE alloc_look_state (
    scope TEXT PRIMARY KEY CHECK(scope = '*' OR scope LIKE 'program:[ap:%]'),
    hard_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(hard_accounts)),
    closed_routes TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(closed_routes)),
    watch_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(watch_accounts)),
    look_at REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1)""",
)


def api():
    """The allocator package under test (never an import alias captured at collection time)."""
    from engine import alloc
    return alloc


# ---------------------------------------------------------------------------- fixtures

def rows(store, table, where="", args=()):
    return [dict(row) for row in store.read(f"SELECT * FROM {table} {where}", args)]


def insert(store, table, **row):
    """Fixture-only row writes through the store's real prefix authorizer."""
    with store.write("alloc" if table.startswith("alloc_") else "meta") as tx:
        tx.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                   tuple(row.values()))


def queue(store, program=P, **extra):
    row = dict(queue_key=program, program=program, updated_at=NOW, updated_by="fixture", source="dan")
    row.update(extra)
    insert(store, "alloc_queue", **row)
    return row


def hold(store, ident, program=P, **extra):
    row = dict(hold_id=ident, queue_key=program, program=program, owner_kind="dan", held_at=NOW - 100,
               release_kind="manual", updated_at=NOW, updated_by="fixture")
    row.update(extra)
    insert(store, "alloc_holds", **row)
    return row


def spike(store, ident="spike-b", program=P):
    insert(store, "alloc_spikes", spike_id=ident, label="A planned spike", starts_at=NOW, release_by=NOW + 9,
           pace=.5, updated_at=NOW, updated_by="fixture")
    insert(store, "alloc_spike_programs", spike_id=ident, program=program)


def ladder(store, ident="ladder-b", scope_kind="program", scope_key=P):
    insert(store, "alloc_ladders", ladder_id=ident, scope_kind=scope_kind, scope_key=scope_key,
           ladder_name="implementers", updated_at=NOW, updated_by="fixture", source="dan")
    insert(store, "alloc_ladder_rungs", ladder_id=ident, tier="preferred", ordinal=0, agent="sol61-xhigh")


def meta_tables(store, *, programs=(), tenure_rows=()):
    """Meta's own index and the seats tenure table, created through their modules' schemas."""
    from engine.meta import index as meta_index
    from engine.seats import tenures as seats_tenures
    meta_index.ensure(store)
    seats_tenures.ensure(store)
    with store.write("meta") as tx:
        for handle, core, status, records in programs:
            tx.execute("INSERT INTO meta_programs(handle, core, status, name, version, updated_at, records) "
                       "VALUES (?,?,?,?,0,?,?)",
                       (handle, core, status, f"Program {core}", NOW, records))
    if tenure_rows:
        # W4-A: ``seats_tenures`` is the one tenure authority; a program Conductor's tenure is scoped to its
        # program and carries its explicit state (open/ended), never a retired ``meta_tenures`` row.
        with store.write("seats") as tx:
            for program, number, session, state, until in tenure_rows:
                tx.execute("INSERT INTO seats_tenures(scope, role, number, title, session, backend, state, "
                           "started_at, ended_at) VALUES (?, 'conductor', ?, 'Conductor', ?, 'opencode', ?, ?, ?)",
                           (f"program:{program}", number, session, state, NOW - 500, until))


@contextmanager
def database(path, *, meta=False, programs=(), tenure_rows=()):
    from engine.store import Store
    with Store.open(path, create=True) as store:
        writer = api().Allocator(store)
        writer.ensure_schema()
        if meta:
            meta_tables(store, programs=programs, tenure_rows=tenure_rows)
        yield store, writer


def live_mail(store):
    from engine.msg import Mail
    Mail.ensure(store)
    with store.write("msg") as tx:
        tx.execute("INSERT INTO msg_counters(key,value,text_value,updated_at) VALUES ('cutover_state',1,'live',?) "
                   "ON CONFLICT(key) DO UPDATE SET value=1,text_value='live',updated_at=excluded.updated_at",
                   (NOW,))
    return Mail(store, clock=lambda: NOW, spawn=lambda *a, **k: None)


def fingerprint(store):
    """Every allocator, mailbox and journal row: a refused write must leave all of it identical."""
    tables = [r["name"] for r in store.read(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND (name LIKE 'alloc_%' OR name LIKE 'msg_%' OR name='engine_events')")]
    return {table: sorted((tuple(row) for row in store.read(f"SELECT * FROM {table}")), key=repr)
            for table in tables}


def old_store(path):
    """A store that still needs the one-time cutover: W1-F2's two tables, one row each, imported_w6_at absent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        for sql in OLD_DDL:
            conn.execute(sql)
        conn.execute("INSERT INTO alloc_program_policy(program,source,updated_by,updated_at) "
                     "VALUES (?,'seed','old fixture',?)", (P, NOW - 100))
        conn.execute("INSERT INTO alloc_look_state(scope,look_at,hard_accounts,version) "
                     "VALUES ('*',?,'[]',7)", (NOW - 100,))
        conn.commit()
    return path


def w4a_store(tmp_path, *, status="active"):
    """A ``W4-A``-shaped store: ``meta_tenures`` dropped, ``seats_tenures`` widened with ``scope`` and ``state``.

    The joined modules already ship that shape (``meta_index.ensure`` drops the retired table and
    ``tenures.ensure`` creates the widened one), so the compatibility surgery below applies only to a store an
    older module built: it never resurrects ``meta_tenures``."""
    from engine.meta import index as meta_index
    from engine.seats import tenures
    from engine.store import Store
    path = tmp_path / "w4a.sqlite3"
    with Store.open(path) as store:
        api().Allocator(store).ensure_schema()
        meta_index.ensure(store)
        tenures.ensure(store)
        with store.write("meta") as tx:
            tx.execute("INSERT INTO meta_programs(handle, core, status, name, version, updated_at) "
                       "VALUES (?,?,?,?,0,?)", (P, "PROG01", status, "Program PROG01", NOW))
            tx.execute("INSERT INTO meta_programs(handle, core, status, name, version, updated_at) "
                       "VALUES (?,?,?,?,0,?)", (Q, "PROG02", "active", "Program PROG02", NOW))
    with closing(sqlite3.connect(path)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "meta_tenures" in tables:
            conn.execute("DROP TABLE meta_tenures")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(seats_tenures)")}
        if "scope" not in columns:
            conn.execute("ALTER TABLE seats_tenures ADD COLUMN scope TEXT")
        if "state" not in columns:
            conn.execute("ALTER TABLE seats_tenures ADD COLUMN state TEXT")
        conn.commit()
    return path


# ---------------------------------------------------------------------------- WO-4

MUTATORS = {
    "create_queue_entry": lambda w, s: w.create_queue_entry(
        queue_key=R, program=R, words="A brand-new program", updated_at=NOW, updated_by="fixture",
        caller_conductor_session=s, now=NOW),
    "set_queue_entry": lambda w, s: w.set_queue_entry(
        queue_key=P, note="Edited by the caller", caller_conductor_session=s, now=NOW),
    "remove_queue_entry": lambda w, s: w.remove_queue_entry(
        queue_key=Q, caller_conductor_session=s, now=NOW),
    "create_hold": lambda w, s: w.create_hold(
        hold_id="hold-new", queue_key=Q, program=Q, owner_kind="dan", held_at=NOW, release_kind="manual",
        updated_at=NOW, updated_by="fixture", caller_conductor_session=s),
    "set_hold": lambda w, s: w.set_hold(
        hold_id="hold-b", reason_text="Edited by the caller", caller_conductor_session=s, now=NOW),
    "lift_hold": lambda w, s: w.lift_hold(
        hold_id="hold-b", reason="Dan lifts it", caller_conductor_session=s, now=NOW),
    "create_spike": lambda w, s: w.create_spike(
        spike_id="spike-new", label="A new spike", starts_at=NOW, release_by=NOW + 9, pace=.5, programs=[P],
        updated_at=NOW, updated_by="fixture", caller_conductor_session=s),
    "set_spike": lambda w, s: w.set_spike(
        spike_id="spike-b", note="Edited by the caller", caller_conductor_session=s, now=NOW),
    "create_ladder": lambda w, s: w.create_ladder(
        ladder_id="ladder-new", scope_kind="program", scope_key=R, ladder_name="implementers",
        updated_at=NOW, updated_by="fixture", source="dan", caller_conductor_session=s),
    "set_ladder": lambda w, s: w.set_ladder(
        ladder_id="ladder-b", pinned=1, caller_conductor_session=s, now=NOW),
    "set_ladder_rungs": lambda w, s: w.set_ladder_rungs(
        ladder_id="ladder-b",
        rungs=[{"ladder_id": "ladder-b", "tier": "preferred", "ordinal": 1, "agent": "opus55-xhigh"}],
        caller_conductor_session=s),
    "remove_ladder": lambda w, s: w.remove_ladder(
        ladder_id="ladder-b", caller_conductor_session=s, now=NOW),
}

PROGRAMS = ((P, "PROG01", "active", None), (Q, "PROG02", "active", None), (R, "PROG03", "active", None))
TENURES = ((P, 1, CONDUCTOR, "open", None), (Q, 1, CONDUCTOR, "open", None), (R, 1, CONDUCTOR, "open", None))


def seed_mutator_fixtures(store):
    queue(store, P)
    queue(store, Q)
    hold(store, "hold-b")
    spike(store)
    ladder(store)


@pytest.mark.parametrize("name", sorted(MUTATORS))
def test_wo4_retired_conductor_refuses_every_mutator_inside_its_transaction(tmp_path, name):
    with database(tmp_path / "engine.sqlite3", meta=True, programs=PROGRAMS, tenure_rows=TENURES) as (store, writer):
        seed_mutator_fixtures(store)
        before = fingerprint(store)
        with pytest.raises(api().ConductorRetiredError, match=STRANGER):
            MUTATORS[name](writer, STRANGER)
        assert fingerprint(store) == before


@pytest.mark.parametrize("name", sorted(MUTATORS))
def test_wo4_the_live_conductor_writes_every_mutator(tmp_path, name):
    with database(tmp_path / "engine.sqlite3", meta=True, programs=PROGRAMS, tenure_rows=TENURES) as (store, writer):
        seed_mutator_fixtures(store)
        before = fingerprint(store)
        MUTATORS[name](writer, CONDUCTOR)
        assert fingerprint(store) != before


def test_wo4_no_caller_session_stays_allowed(tmp_path):
    """Dan, the Manager and every internal writer name no Conductor session: nothing is fenced for them."""
    with database(tmp_path / "engine.sqlite3", meta=True, programs=PROGRAMS, tenure_rows=TENURES) as (store, writer):
        seed_mutator_fixtures(store)
        writer.set_queue_entry(queue_key=P, note="An operator edit", now=NOW)
        assert rows(store, "alloc_queue", "WHERE queue_key=?", (P,))[0]["note"] == "An operator edit"


def test_wo4_sealed_program_and_handed_over_tenure_refuse(tmp_path):
    with database(tmp_path / "engine.sqlite3", meta=True, programs=PROGRAMS, tenure_rows=TENURES) as (store, writer):
        seed_mutator_fixtures(store)
        with store.write("meta") as tx:
            tx.execute("UPDATE meta_programs SET status='sealed' WHERE handle=?", (P,))
        with pytest.raises(api().ConductorRetiredError, match="sealed"):
            writer.set_queue_entry(queue_key=P, note="Denied", caller_conductor_session=CONDUCTOR, now=NOW)
        with store.write("meta") as tx:
            tx.execute("UPDATE meta_programs SET status='active' WHERE handle=?", (P,))
        with store.write("seats") as tx:
            # W4-A: a handover ends the program-scoped Conductor tenure; the fence answers from seats_tenures.
            tx.execute("UPDATE seats_tenures SET state='ended', ending='handed_over', ended_at=? "
                       "WHERE scope=? AND role='conductor' AND session=?",
                       (NOW, f"program:{P}", CONDUCTOR))
        with pytest.raises(api().ConductorRetiredError, match="holds no live tenure"):
            writer.set_queue_entry(queue_key=P, note="Denied", caller_conductor_session=CONDUCTOR, now=NOW)


def test_wo4_require_live_conductor_falls_through_to_seats_tenures(tmp_path):
    """No tenure for the program refuses; the one ``seats_tenures`` row scoped to it, open, is what passes."""
    with database(tmp_path / "engine.sqlite3", meta=True, programs=PROGRAMS) as (store, writer):
        seed_mutator_fixtures(store)
        with pytest.raises(api().ConductorRetiredError, match="holds no live tenure"):
            writer.set_queue_entry(queue_key=P, note="Denied", caller_conductor_session=CONDUCTOR, now=NOW)
        with store.write("seats") as tx:
            tx.execute("INSERT INTO seats_tenures(scope, role, number, title, session, backend, state, started_at) "
                       "VALUES (?, 'conductor', 1, 'Conductor', ?, 'opencode', 'open', ?)",
                       (f"program:{P}", CONDUCTOR, NOW - 100))
        writer.set_queue_entry(queue_key=P, note="Allowed", caller_conductor_session=CONDUCTOR, now=NOW)
        assert rows(store, "alloc_queue", "WHERE queue_key=?", (P,))[0]["note"] == "Allowed"


def test_wo4_w4a_seats_tenures_shape_without_meta_tenures(tmp_path):
    """W4-A drops ``meta_tenures`` and keys a conductor tenure by ``scope`` and ``state``; the fence still answers."""
    from engine.store import Store
    path = w4a_store(tmp_path)
    with Store.open(path) as store:
        writer = api().Allocator(store)
        seed_mutator_fixtures(store)
        before = fingerprint(store)
        with pytest.raises(api().ConductorRetiredError, match="holds no live tenure"):
            writer.set_queue_entry(queue_key=P, note="Denied", caller_conductor_session=CONDUCTOR, now=NOW)
        assert fingerprint(store) == before
        with store.write("seats") as tx:
            tx.execute("INSERT INTO seats_tenures(role, number, title, session, backend, started_at, scope, state) "
                       "VALUES ('conductor',1,'Conductor',?,'opencode',?,?,'open')",
                       (CONDUCTOR, NOW - 100, f"program:{P}"))
        writer.set_queue_entry(queue_key=P, note="Allowed", caller_conductor_session=CONDUCTOR, now=NOW)
        assert rows(store, "alloc_queue", "WHERE queue_key=?", (P,))[0]["note"] == "Allowed"
        with store.write("seats") as tx:
            tx.execute("UPDATE seats_tenures SET ended_at=? WHERE session=?", (NOW, CONDUCTOR))
        with pytest.raises(api().ConductorRetiredError, match="holds no live tenure"):
            writer.set_queue_entry(queue_key=P, note="Denied again", caller_conductor_session=CONDUCTOR, now=NOW)
        assert rows(store, "alloc_queue", "WHERE queue_key=?", (P,))[0]["note"] == "Allowed"


def test_wo4_w4a_seats_tenure_must_be_open_and_scoped_to_the_program(tmp_path):
    from engine.store import Store
    path = w4a_store(tmp_path)
    with Store.open(path) as store:
        writer = api().Allocator(store)
        seed_mutator_fixtures(store)
        with store.write("seats") as tx:
            # Another program's open tenure and this program's closed one: neither is a tenure of P.
            tx.execute("INSERT INTO seats_tenures(role, number, title, session, backend, started_at, scope, state) "
                       "VALUES ('conductor',1,'Conductor',?,'opencode',?,?,'open')",
                       (CONDUCTOR, NOW - 100, f"program:{Q}"))
            tx.execute("INSERT INTO seats_tenures(role, number, title, session, backend, started_at, ended_at, "
                       "scope, state) VALUES ('conductor',2,'Conductor',?,'opencode',?,?,?,'ended')",
                       (CONDUCTOR, NOW - 100, NOW - 50, f"program:{P}"))
        with pytest.raises(api().ConductorRetiredError, match="holds no live tenure"):
            writer.set_queue_entry(queue_key=P, note="Denied", caller_conductor_session=CONDUCTOR, now=NOW)


# ---------------------------------------------------------------------------- WO-5

@pytest.mark.parametrize("records,expected", [
    ({"resumed_at": NOW - 10}, "released"),
    ({"card": {"resumed_at": NOW - 10}}, "released"),
    ({"resumed_at": NOW - 200}, "active"),
])
def test_wo5_alloc_step_reads_resumed_at_from_meta_programs_records(tmp_path, records, expected):
    with database(tmp_path / "engine.sqlite3", meta=True,
                  programs=((P, "PROG01", "active", json.dumps(records)),)) as (store, writer):
        queue(store, P)
        hold(store, "resume-hold", release_kind="resume", held_at=NOW - 100)
        from engine.keeper import Keeper
        keeper = Keeper(store, boot_at=NOW, clock=lambda: NOW)
        keeper._alloc_step(NOW)
        assert rows(store, "alloc_holds", "WHERE hold_id='resume-hold'")[0]["state"] == expected


def test_wo5_alloc_step_without_a_records_column_keeps_resume_holds(tmp_path):
    """An older ``meta_programs`` (no ``records``) must not break the pass, and no card resume is guessed."""
    path = tmp_path / "engine.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE meta_programs(handle TEXT PRIMARY KEY, core TEXT, status TEXT)")
        conn.execute("INSERT INTO meta_programs(handle, core, status) VALUES (?,?,?)", (P, "PROG01", "active"))
        conn.commit()
    with database(path) as (store, writer):
        queue(store, P)
        hold(store, "resume-hold", release_kind="resume", held_at=NOW - 100)
        from engine.keeper import Keeper
        keeper = Keeper(store, boot_at=NOW, clock=lambda: NOW)
        assert keeper._alloc_step(NOW) == []
        assert rows(store, "alloc_holds", "WHERE hold_id='resume-hold'")[0]["state"] == "active"


def test_wo5_empty_blocker_sealed_hold_stays_active(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store, P)
        queue(store, Q)
        hold(store, "sealed-empty", release_kind="sealed")
        hold(store, "sealed-blocked", program=Q, release_kind="sealed")
        insert(store, "alloc_hold_blockers", hold_id="sealed-blocked", blocker_program=P)
        summary = writer.reconcile_step(NOW, sealed_programs={P, Q}, card_resumes={}, mail_states={})
        assert summary["released_holds"] == 1
        assert rows(store, "alloc_holds", "WHERE hold_id='sealed-empty'")[0]["state"] == "active"
        assert rows(store, "alloc_holds", "WHERE hold_id='sealed-blocked'")[0]["state"] == "released"


# ---------------------------------------------------------------------------- WO-8

def _policy_call(writer, **extra):
    values = dict(message_body="Pause this program and close Claude.", message_key="policy-1", mail=None,
                  state="paused", closed_families=["claude"], role_seats={"implementer": "sol61-xhigh"},
                  extra_seats=["quick-a", "quick-b"], source="manager", updated_by="fixture", now=NOW)
    values.update(extra)
    return writer.set_policy_and_notify(P, **values)


def test_wo8_state_verb_closed_families_seats_and_custom_mail(tmp_path, monkeypatch):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        custom = live_mail(store)
        sent = []
        actual = custom.send
        monkeypatch.setattr(custom, "send", lambda **kw: (sent.append(dict(kw)), actual(**kw))[1])
        monkeypatch.setattr(writer.mail, "send", lambda **kw: pytest.fail("the default outbox was used"))
        first = _policy_call(writer, mail=custom)
        assert len(sent) == 1
        directive = rows(store, "alloc_directives")[0]
        assert directive["verb"] == "pause"
        assert directive["has_closed_families"] == 1
        assert json.loads(directive["closed_families_json"]) == ["claude"]
        seats = rows(store, "alloc_directive_seats")
        assert {(row["role_or_ladder"], row["rank_order"], row["agent"]) for row in seats} == {
            ("implementer", 0, "sol61-xhigh"), ("extra_seat", 0, "quick-a"), ("extra_seat", 1, "quick-b")}
        policy = rows(store, "alloc_program_policy")[0]
        assert policy["state"] == "paused" and json.loads(policy["closed_families"]) == ["claude"]
        before = fingerprint(store)
        assert _policy_call(writer, mail=custom) == first
        assert fingerprint(store) == before and len(sent) == 1


@pytest.mark.parametrize("change", [
    {"state": "halted"}, {"state": "active"}, {"closed_families": ["chatgpt"]}, {"add_closed": ["grok"]},
    {"remove_closed": ["claude"]}, {"role_seats": {"implementer": "opus55-xhigh"}},
    {"set_seats": {"implementer": "opus55-xhigh"}}, {"extra_seats": ["quick-c"]}, {"add_extra": ["quick-c"]},
    {"lines_cap": 3}, {"line_summary": "Something else"},
])
def test_wo8_changed_policy_delta_under_one_message_key_is_a_conflict(tmp_path, change):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        _policy_call(writer)
        before = fingerprint(store)
        with pytest.raises(api().ConflictError, match="idempotency_key_conflict"):
            _policy_call(writer, **change)
        assert fingerprint(store) == before


def test_wo8_unknown_policy_state_is_refused_before_anything(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        before = fingerprint(store)
        with pytest.raises(ValueError, match="unknown policy state"):
            _policy_call(writer, state="running")
        assert fingerprint(store) == before


def _commit_directive(writer, *, ident, program=P, disposition="effective", look="look-1", slot=0, **extra):
    directive = {"directive_id": ident, "look_id": look, "program": program, "verb": "run", "why": "A steer",
                 "has_lines": 1, "lines": 2, "disposition": disposition}
    directive.update(extra)
    actuation = api().ActuationRecord(actuation_id="act-" + ident, look_id=look, slot=slot, kind="steer",
                                      subject=program, mode="live", at=NOW)
    return writer.commit_directive_and_notify(
        program=program, directive=directive, seats=(), actuation=actuation, message_body="Run two lines.",
        message_key="m-" + ident, kind="steer", source="manager", updated_by="fixture", now=NOW)


def test_wo8_commit_checks_the_cross_id_and_program_witnesses_before_returning_a_cached_tuple(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        _commit_directive(writer, ident="d1")
        _commit_directive(writer, ident="dq", program=Q, slot=1)
        # An actuation that points at another program's directive, under this directive's own idempotency key.
        insert(store, "alloc_actuations", actuation_id="act-d1-foreign", look_id="look-1", slot=4, kind="steer",
               subject=P, mode="dry_run", submission_state="sent", application_state="applied",
               directive_id="dq", at=NOW)
        before = fingerprint(store)
        with pytest.raises(api().ConflictError, match="idempotency_key_conflict"):
            writer.commit_directive_and_notify(
                program=P, directive={"directive_id": "d1", "look_id": "look-1", "program": P, "verb": "run",
                                      "why": "A steer", "has_lines": 1, "lines": 2},
                seats=(), actuation=api().ActuationRecord(actuation_id="act-d1-foreign", look_id="look-1",
                                                          slot=4, kind="steer", subject=P, mode="live", at=NOW),
                message_body="Run two lines.", message_key="m-d1", source="manager", updated_by="fixture", now=NOW)
        assert fingerprint(store) == before


def test_wo8_proposed_directive_leaves_the_effective_one_standing(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        _commit_directive(writer, ident="effective-1")
        effective = rows(store, "alloc_directives", "WHERE disposition='effective'")
        assert [row["directive_id"] for row in effective] == ["effective-1"]
        _, directive, _, _ = _commit_directive(writer, ident="proposal-1", disposition="proposed", slot=3)
        assert directive["disposition"] == "proposed"
        assert directive["supersedes_directive_id"] is None
        assert [row["directive_id"] for row in rows(store, "alloc_directives", "WHERE disposition='effective'")] == [
            "effective-1"]


def test_wo8_effective_directive_still_supersedes_the_current_one(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        _commit_directive(writer, ident="first")
        _, directive, _, _ = _commit_directive(writer, ident="second", look="look-2")
        assert directive["supersedes_directive_id"] == "first"
        assert rows(store, "alloc_directives", "WHERE directive_id='first'")[0]["disposition"] == "superseded"


# ---------------------------------------------------------------------------- WO-9

def test_wo9_actuation_writes_refuse_an_unimported_store(tmp_path):
    from engine.store import Store
    path = old_store(tmp_path / "engine.sqlite3")
    with Store.open(path) as store:
        writer = api().Allocator(store)
        for call in (
            lambda: writer.attach_external_child("act", child_pid=1, child_pgid=1),
            lambda: writer.finish_external_actuation("act", submission_state="sent", application_state="applied"),
            lambda: writer.resolve_external_actuation("act", outcome="never-started", reason="Checked"),
        ):
            with pytest.raises(api().CoverageError, match="w6_cutover_import_required"):
                call()


def test_wo9_non_live_starts_and_switches_never_refuse_a_live_one(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store, P)
        writer.begin_external_actuation(kind="start", subject=P, look_id="look-1", slot=0, mode="dry_run", now=NOW)
        assert rows(store, "alloc_queue")[0]["start_attempted"] == 0
        writer.begin_external_actuation(kind="start", subject=P, look_id="look-1", slot=1, mode="rehearsal", now=NOW)
        assert rows(store, "alloc_queue")[0]["start_attempted"] == 0
        writer.begin_external_actuation(kind="start", subject=P, look_id="look-1", slot=2, mode="live", now=NOW)
        assert rows(store, "alloc_queue")[0]["start_attempted"] == 1
        with pytest.raises(api().ConflictError, match="start_already_attempted"):
            writer.begin_external_actuation(kind="start", subject=P, look_id="look-1", slot=3, mode="live", now=NOW)


def test_wo9_non_live_login_switches_never_refuse_a_live_one(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        params = dict(kind="login_switch", subject=P, look_id="look-1", pool="claude",
                      selected_account="claude:personal", target_account="claude:third")
        writer.begin_external_actuation(slot=0, mode="dry_run", now=NOW, **params)
        writer.begin_external_actuation(slot=1, mode="rehearsal", now=NOW, **params)
        writer.begin_external_actuation(slot=2, mode="live", now=NOW, **params)
        with pytest.raises(api().ConflictError, match="login_switch_in_flight"):
            writer.begin_external_actuation(slot=3, mode="live", now=NOW + 1, **params)


def _external_row(store, ident, *, kind="start", state="submitted", **extra):
    row = dict(actuation_id=ident, look_id="look-1", slot=int(extra.pop("slot", 0)), kind=kind, subject=P,
               mode="live", submission_state=state, application_state="pending", at=NOW,
               owner_pid=1, owner_start_ticks=0, owner_boot_id="")
    row.update(extra)
    insert(store, "alloc_actuations", **row)
    return row


def test_wo9_resolve_refuses_a_settled_row_and_a_kind_its_outcome_cannot_describe(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        _external_row(store, "start-1", slot=0)
        writer.resolve_external_actuation("start-1", outcome="never-started", reason="Proved",
                                          override_uncertainty=True, now=NOW)
        with pytest.raises(api().ConflictError, match="actuation_already_settled"):
            writer.resolve_external_actuation("start-1", outcome="never-started", reason="Again", now=NOW)
        _external_row(store, "switch-1", kind="login_switch", slot=1, pool="claude")
        with pytest.raises(ValueError, match="never-started"):
            writer.resolve_external_actuation("switch-1", outcome="never-started", reason="Wrong kind", now=NOW)
        _external_row(store, "start-2", slot=2)
        with pytest.raises(ValueError, match="not-switched"):
            writer.resolve_external_actuation("start-2", outcome="not-switched", reason="Wrong kind", now=NOW)
        _external_row(store, "notice-1", kind="manager_notice", slot=3)
        with pytest.raises(ValueError, match="unsupported actuation kind"):
            writer.resolve_external_actuation("notice-1", outcome="never-started", reason="Not an external kind",
                                              now=NOW)


def test_wo9_resolve_clears_the_covering_notices_in_its_own_transaction(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        for notice_id, code, subject_pool, program in (("start-cover", "start_unconfirmed", None, P),
                                                       ("start-other", "start_unconfirmed", None, Q),
                                                       ("switch-cover", "login_switch_due", "claude", P)):
            insert(store, "alloc_notices", notice_id=notice_id, look_id="look-1" if notice_id != "start-other"
                   else "look-2", scope="cockpit_attention", code=code, state="active", severity="action",
                   subject_program=None if subject_pool else program, subject_pool=subject_pool or "",
                   signature_sha256="a" * 64, headline="Attention", first_seen_at=NOW, last_seen_at=NOW)
        _external_row(store, "start-1", slot=0)
        writer.resolve_external_actuation("start-1", outcome="never-started", reason="Proved",
                                          override_uncertainty=True, now=NOW)
        _external_row(store, "switch-1", kind="login_switch", slot=1, pool="claude")
        writer.resolve_external_actuation("switch-1", outcome="not-switched", reason="Proved",
                                          override_uncertainty=True, now=NOW)
        states = {row["notice_id"]: row["state"] for row in rows(store, "alloc_notices")}
        assert states == {"start-cover": "cleared", "start-other": "active", "switch-cover": "cleared"}


def test_wo9_confirmed_requires_a_known_root_when_meta_programs_exists(tmp_path):
    with database(tmp_path / "engine.sqlite3", meta=True, programs=((P, "PROG01", "active", None),)) as (store,
                                                                                                      writer):
        _external_row(store, "start-1", slot=0)
        with pytest.raises(api().CoverageError, match="unverified_confirmed_root"):
            writer.resolve_external_actuation("start-1", outcome="confirmed", reason="Rooted elsewhere", root=Q, now=NOW)
        assert rows(store, "alloc_actuations", "WHERE actuation_id='start-1'")[0]["submission_state"] == "submitted"
        writer.resolve_external_actuation("start-1", outcome="confirmed", reason="Rooted", root=P, now=NOW)
        final = rows(store, "alloc_actuations", "WHERE actuation_id='start-1'")[0]
        assert (final["application_state"], final["resolution_basis"]) == ("applied", "effect_confirmed")


def test_wo9_confirmed_without_a_meta_programs_table_still_resolves(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        _external_row(store, "start-1", slot=0)
        writer.resolve_external_actuation("start-1", outcome="confirmed", reason="Rooted", root=R, now=NOW)
        assert rows(store, "alloc_actuations", "WHERE actuation_id='start-1'")[0]["started_root"] == R


def test_wo9_corrupt_pid_witness_fails_closed_while_no_pid_keeps_the_override_route(tmp_path):
    import os
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        _external_row(store, "corrupt", slot=0, child_pid=os.getpid(), child_start_ticks=None)
        with pytest.raises(api().CoverageError, match="corrupt_child_witness"):
            writer.resolve_external_actuation("corrupt", outcome="never-started", reason="Proved",
                                              override_uncertainty=True, now=NOW)
        _external_row(store, "unwitnessed", slot=1)
        with pytest.raises(api().CoverageError, match="unwitnessed_spawn_window_requires_override"):
            writer.resolve_external_actuation("unwitnessed", outcome="never-started", reason="Proved", now=NOW)
        writer.resolve_external_actuation("unwitnessed", outcome="never-started", reason="Proved",
                                          override_uncertainty=True, now=NOW)
        assert rows(store, "alloc_actuations", "WHERE actuation_id='unwitnessed'")[0]["resolution_basis"] == (
            "operator_uncertainty_override")


def test_wo9_unreadable_proc_fails_closed(tmp_path, monkeypatch):
    import proc_witness
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        # No child pid to compare, but a recorded process group: the only /proc read must not answer "dead".
        _external_row(store, "start-1", slot=0, child_pgid=2)

        class Unreadable:
            """A ``/proc`` root whose every stat read and directory listing fails as an unreadable mount."""

            def __init__(self, *args, **kwargs):
                pass

            def __truediv__(self, other):
                return self

            def read_text(self, *args, **kwargs):
                raise OSError("/proc is unavailable")

            def iterdir(self):
                raise OSError("/proc is unavailable")

        monkeypatch.setattr(proc_witness, "PROC", Unreadable())
        with pytest.raises(api().CoverageError, match="proc_unreadable"):
            writer.resolve_external_actuation("start-1", outcome="never-started", reason="Proved",
                                              override_uncertainty=True, now=NOW)


# ---------------------------------------------------------------------------- WO-10

def test_wo10_actuation_keeps_its_change_evidence_and_the_ledger_its_dwell_stamps(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        queue(store, P)
        act = api().ActuationRecord(actuation_id="act-1", look_id="look-1", slot=0, kind="steer", subject=P,
                                    mode="live", line_changed=1, seat_changed=1,
                                    credit_at_change={"claude:personal": 12.5},
                                    line_credit_at_change={"claude:personal": 3.5},
                                    decision_kind="steer", decision_sequence=7, batch_sequence=3,
                                    detail={"why": "More lines", "loop_mode": "acting"}, at=NOW)
        writer.commit_directive_and_notify(
            program=P, directive={"directive_id": "d1", "look_id": "look-1", "program": P, "verb": "run",
                                  "why": "More lines", "has_lines": 1, "lines": 2},
            seats=(), actuation=act, message_body="Run two lines.", message_key="m-wo10", kind="steer",
            source="allocator_loop", updated_by="fixture", now=NOW)
        row = rows(store, "alloc_actuations", "WHERE actuation_id='act-1'")[0]
        assert (row["line_changed"], row["seat_changed"]) == (1, 1)
        assert json.loads(row["credit_at_change_json"]) == {"claude:personal": 12.5}
        assert json.loads(row["line_credit_at_change_json"]) == {"claude:personal": 3.5}
        assert (row["decision_kind"], row["decision_sequence"], row["batch_sequence"]) == ("steer", 7, 3)
        assert json.loads(row["detail_json"]) == {"why": "More lines", "loop_mode": "acting"}
        version = rows(store, "alloc_look_state", "WHERE scope='*'")[0]["version"]
        writer.commit_look_checkpoint(expected_look_version=version, look_id="look-1", now=NOW, programs={
            P: {"stand_since": NOW - 50, "last_steer_at": NOW - 40, "line_change_at": NOW - 30,
                "line_credit_initialized": 1}})
        stamped = rows(store, "alloc_queue")[0]
        assert (stamped["stand_since"], stamped["last_steer_at"], stamped["line_change_at"],
                stamped["line_credit_initialized"]) == (NOW - 50, NOW - 40, NOW - 30, 1)
        version = rows(store, "alloc_look_state", "WHERE scope='*'")[0]["version"]
        writer.commit_look_checkpoint(expected_look_version=version, look_id="look-2", now=NOW + 10,
                                      programs={P: {"window_ledger": {"window-1": {"spent": 4}}}})
        kept = rows(store, "alloc_queue")[0]
        assert (kept["stand_since"], kept["last_steer_at"], kept["line_change_at"],
                kept["line_credit_initialized"]) == (NOW - 50, NOW - 40, NOW - 30, 1)
        assert json.loads(kept["window_ledger_json"]) == {"window-1": {"spent": 4}}


# ---------------------------------------------------------------------------- WO-11

def test_wo11_prune_step_reaches_past_the_already_eligible_artifacts(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        old = NOW - 31 * 86400
        for index in range(55):
            insert(store, "alloc_artifacts", artifact_id=f"artifact-{index}", look_id=f"look-{index}",
                   artifact_kind="problem_input", path=f"/tmp/artifact-{index}.json", sha256="a" * 64,
                   size_bytes=1, created_at=old + index, reclaim_eligible=1 if index < 50 else 0)
        writer.prune_step(NOW, after=None, limit=50)
        eligible = rows(store, "alloc_artifacts", "WHERE reclaim_eligible=1")
        assert len(eligible) == 55


def test_wo11_alloc_prune_starts_at_most_one_reclaim_child_and_none_for_foreign_paths(tmp_path, monkeypatch):
    import engine.keeper as keeper_module
    import published_source
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        from engine.keeper import Keeper
        keeper = Keeper(store, boot_at=NOW, clock=lambda: NOW)
        state = tmp_path / "state"
        monkeypatch.setenv("XDG_STATE_HOME", str(state))
        monkeypatch.setattr(published_source, "stable_entry", lambda *a, **k: "/bin/true")
        started = []

        class Child:
            def __init__(self):
                self.running = True

            def poll(self):
                return None if self.running else 0

        def launch(*args, **kwargs):
            started.append(Child())
            return started[-1]

        monkeypatch.setattr(keeper_module.subprocess, "Popen", launch)
        inside = state / "opencode-companion" / "allocator" / "artifact.json"
        inside.parent.mkdir(parents=True)
        inside.write_text("{}")
        insert(store, "alloc_artifacts", artifact_id="inside", look_id="look-old", artifact_kind="problem_input",
               path=str(inside), sha256="a" * 64, size_bytes=1, created_at=NOW - 31 * 86400, reclaim_eligible=0)
        keeper._alloc_prune(NOW)
        keeper._alloc_prune(NOW + 1)
        assert len(started) == 1
        started[-1].running = False
        keeper._alloc_prune(NOW + 2)
        assert len(started) == 2
        # A row whose file lies outside the allocator state directory is never a reason to start a child.
        started.clear()
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_artifacts SET path=?, reclaim_eligible=1 WHERE artifact_id='inside'",
                       (str(tmp_path / "elsewhere.json"),))
        keeper._alloc_reclaim_proc = None
        keeper._alloc_prune(NOW + 3)
        assert started == []
