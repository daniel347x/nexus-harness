"""Immutable acceptance contract: L7WER9 rev 6, section 9, P1.

Shared test-only adapters live here because the dispatch permits exactly nine files.
``adapt`` binds an internal function's declared arguments, never substitutes its
implementation. Public signatures are called directly. Missing future modules fail
inside a test, not during collection. SQLite, transactions and constraints are real.
"""
from __future__ import annotations

import dataclasses
import importlib
import inspect
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace as NS

import pytest
import yaml

from engine.store import Store

ROOT = Path(__file__).resolve().parents[1]
P, SIGNAL, SOCKET = "[ap:PROG01]", "[ap:SWSMP1]", "[ap:WORK01]"
E = "ses_000000000001abcdefghijklmn"
I = "msg_000000000001abcdefghijklmn"
T = 1_800_000_000.0


def load(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name or name.startswith(exc.name + "."):
            pytest.fail(f"Required W6 production module is not implemented: {name}", pytrace=False)
        raise


def need(obj, name):
    assert hasattr(obj, name), f"Required W6 surface is not implemented: {obj!r}.{name}"
    return getattr(obj, name)


def adapt(fn, **available):
    """Bind only named internal seams; never catch errors raised by the real body."""
    args, kwargs = [], {}
    for name, parameter in inspect.signature(fn).parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        if name not in available:
            assert parameter.default is not parameter.empty, (
                f"Test adapter needs a value for internal seam {fn.__qualname__}.{name}")
            continue
        if parameter.kind is parameter.POSITIONAL_ONLY:
            args.append(available[name])
        else:
            kwargs[name] = available[name]
    return fn(*args, **kwargs)


def data(value):
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    return dict(value)


def columns(store, table):
    return {r["name"] for r in store.read(f"PRAGMA table_info({table})")}


def one(store, sql, args=()):
    rows = store.read(sql, args)
    assert len(rows) == 1, (sql, rows)
    return dict(rows[0])


def logical_dump(store):
    """A full relational witness, including events and gates, not a WAL file hash."""
    names = [r["name"] for r in store.read(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: sorted((tuple(r) for r in store.read(f'SELECT * FROM "{name}"')), key=repr)
            for name in names}


def meta_for(store, records=None, now=T):
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    return Meta(store, None, feeds={"claude": MemoryClaude(), "opencode": MemoryOpenCode(),
                                  "journal": MemoryJournal(), "records": records or MemoryRecords()},
                clock=lambda: now)


def seed_program(store, handle=P, **extra):
    from engine.meta import index
    index.ensure(store)
    row = {"handle": handle, "core": handle[4:-1], "root_id": "12345678-0000-4000-8000-000000000001",
           "kind": "quick", "status": "running", "name": f"{handle} Example program",
           "version": 1, "updated_at": T, "read_at": T, "records": {}, "registry": [], **extra}
    with store.write("meta") as tx:
        index.put_program(tx, row)
    return row


def prog_for(store, *, migrated=True, verified=False):
    cls = need(load("engine.prog.store"), "ProgRecords")
    cls.ensure(store)
    owner = cls(store, clock=lambda: T)
    owner.mark_migrated(at=T - 1)
    if migrated:
        need(owner, "mark_engine_typed_migrated")(at=T)
    if verified:
        need(owner, "mark_engine_typed_verified")(at=T + 1)
    return owner


@pytest.fixture
def db(tmp_path):
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        yield store


BACKFILL = (
    ("sb:start:1", {}, "sb", "start_seat", "sb:start:1"),
    ("sb:start_seat:2", {"socket": SOCKET}, "sb", "start_seat", SOCKET),
    ("sb:wake:3", {"target": P}, "sb", "wake", P),
    ("sb:write:4", {}, "sb", "write", "sb:write:4"),
    ("told:5", {}, "sb", "watch_told", "told:5"),
    ("sb:custom:6", {"kind": "route_return"}, "sb", "route_return", "sb:custom:6"),
    ("sb:empty:7", {"kind": ""}, "sb", "sb_action", "sb:empty:7"),
    ("seats:8", {}, "seats", "send", "seats:8"),
    ("desk:9", {}, "desk", "send", "desk:9"),
    ("plain:10", {"socket": "", "target": P}, "msg", "send", P),
)


def test_engine_once_typed_columns_and_backfill(tmp_path, monkeypatch):
    import engine.store as module
    complete = module.ENGINE_SCHEMA
    assert len(complete) >= 7, "P1 must append ENGINE_SCHEMA Step 7"
    with monkeypatch.context() as patch:
        patch.setattr(module, "ENGINE_SCHEMA", complete[:6])
        store = Store.open(tmp_path / "legacy.sqlite3", create=True)
    try:
        with store.write("engine") as tx:
            for key, intent, *_ in BACKFILL:
                tx.execute("INSERT INTO engine_once(key,intent,intent_at) VALUES (?,?,?)",
                           (key, json.dumps(intent), T - 100))
        store.schema("engine", complete[:7])
        assert {"owner_module", "intent_kind", "target_key"} <= columns(store, "engine_once")
        assert not store.read("SELECT 1 FROM sqlite_master WHERE name='engine_once_require_typed'"), (
            "Step 7 is transitional; enforcement belongs to Step 8")
        for key, _, owner, kind, target in BACKFILL:
            r = one(store, "SELECT * FROM engine_once WHERE key=?", (key,))
            assert (r["owner_module"], r["intent_kind"], r["target_key"]) == (owner, kind, target)
        sql = one(store, "SELECT sql FROM sqlite_master WHERE name='engine_once_owner_kind'")["sql"]
        assert "WHERE" in sql.upper() and "outcome IS NULL".lower() in sql.lower()
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("engine") as tx:
                tx.execute("UPDATE engine_once SET owner_module='not_a_module'")
        store.schema("engine", complete)
    finally:
        store.close()


def test_door_send_passes_msg_send_key_and_preserves_guard(db):
    from engine.door import Door, Native
    import engine.store as module
    cancelled = need(module, "OnceCancelled")

    class NativeOwner:
        backend = "opencode"

        def __init__(self):
            self.sent = []

        def mint(self):
            return I

        def look(self, *args):
            return None

        def send(self, session, message, **kwargs):
            self.sent.append((session, message, kwargs))
            return Native("delivered", "Fixture receipt", message)

    native = NativeOwner()
    door = Door(db, {"opencode": native})
    observed = []

    def no(snap):
        observed.append(snap.read("SELECT count(*) FROM engine_once")[0][0])
        return False

    with pytest.raises(cancelled):
        door.send(E, "A guarded message.", key="sb:guarded", label="Fixture", guard=no)
    assert observed == [0] and not native.sent
    assert not db.read("SELECT * FROM engine_once")
    door.send(E, "A guarded message.", key="sb:permitted", label="Fixture", guard=lambda snap: True)
    r = one(db, "SELECT * FROM engine_once WHERE key='sb:permitted'")
    assert (r["owner_module"], r["intent_kind"], r["target_key"]) == ("msg", "send", "sb:permitted")
    assert len(native.sent) == 1


def test_p1_act_intend_backfills_omitted_typed_fields_from_key(db):
    # Both contractual stages remain testable after the immutable files join P8.
    assert {"owner_module", "intent_kind", "target_key"} <= columns(db, "engine_once")
    enforced = bool(db.read("SELECT 1 FROM sqlite_master WHERE name='engine_once_require_typed'"))
    for key, intent, owner, kind, target in BACKFILL:
        with db.once(key) as act:
            if enforced:
                with pytest.raises(ValueError):
                    act.intend(intent)
                act.intend(intent, owner_module=owner, intent_kind=kind, target_key=target)
            else:
                act.intend(intent)
        r = one(db, "SELECT * FROM engine_once WHERE key=?", (key,))
        assert (r["owner_module"], r["intent_kind"], r["target_key"]) == (owner, kind, target)
    pending = list(db.intents_pending())
    assert all(hasattr(p, k) for p in pending for k in ("owner_module", "intent_kind", "target_key"))
    only_sb = need(db, "pending_once")(owner_module="sb", intent_kind="wake")
    assert [data(r)["key"] for r in only_sb] == ["sb:wake:3"]


def settle_fixture(store):
    """Effect spy at the Switchboard boundary; all selected obligations are real rows."""
    from engine.keeper import Keeper
    from engine.switchboard import actions
    actions.ensure(store)
    with store.write("sb") as tx:
        # Only established columns are used; no child process or native runtime is faked as a SQLite row.
        tx.execute("INSERT INTO sb_actions(key,kind,state,intended_at,would) VALUES (?,?,?,?,?)",
                   ("sb:orphan", "wake", "intended", T - 1000, 0))
    seen = []
    keeper = Keeper.__new__(Keeper)
    keeper.store = store
    keeper.switchboard = NS(settle=lambda key, **kw: seen.append((key, kw)) or key)
    keeper.mail = NS(is_live=lambda: True)
    keeper.door = NS()
    keeper._settle(T)
    return seen


def test_keeper_settle_dispatches_by_typed_columns_and_recovers_sb_orphans(db):
    for key, owner in (("not-a-prefix", "sb"), ("sb:actually-mail", "msg")):
        with db.once(key) as act:
            act.intend({"kind": "wake"}, owner_module=owner, intent_kind="wake", target_key=key)
    with db.write("engine") as tx:
        tx.execute("UPDATE engine_once SET intent_at=?", (T - 1000,))
    seen = settle_fixture(db)
    assert {key for key, _ in seen} == {"not-a-prefix", "sb:orphan"}
    for key, kwargs in seen:
        assert kwargs.get("intent_kind") == "wake" and kwargs.get("target_key") == key


def test_prog_kinds_registered_and_record_only(db):
    import engine.store as module
    import oc_inbox_agent
    for kind in ("prog.pause_changed", "prog.config_changed"):
        assert kind in need(module, "PROG_KINDS")
        assert kind in module.EVENT_KINDS
        assert module.WRITERS[kind] == ("prog",)
        assert kind in oc_inbox_agent.RECORD_ONLY
        db.event("prog", kind, program=P, at=T)
    assert [r["kind"] for r in db.events()] == ["prog.pause_changed", "prog.config_changed"]
    assert ("meta", "prog") in module.OUTBOX_WRITES or frozenset(("meta", "prog")) in module.OUTBOX_WRITES


def yaml_body(text):
    return yaml.safe_load(text.replace("```yaml", "").replace("```", "").strip())


def test_islands_round_trip_and_targeted_replace():
    islands = load("engine.meta.islands")
    records = {
        "program_interface": {"handle": P, "kind": "full", "job_ap": "[ap:JOB001]",
                              "skyview_ap": "[ap:SKY001]", "brief_ap": "[ap:BRF001]"},
        "policy": {"kind": "quick", "policy_source": "quick_policy",
                   "policy": {"profile": "quick", "allow": ["ordinary work"]}},
        "quick_state": {"state": "running", "kind": "quick"},
        "program_pause": {"paused_at": "2027-01-15T08:00:00Z", "by": "Dan", "via": "cli",
                          "why": "Preserve these words: café.", "until": "2027-01-15T09:00:00Z"},
    }
    for key, record in records.items():
        fn = need(islands, "render_" + key)
        rendered = fn(record)
        assert rendered == fn(dict(reversed(list(record.items())))), "Rendering must be deterministic"
        assert key in yaml_body(rendered)
        note = "Before prose.\n```yaml\nunrelated:\n  text: Keep this exact sibling.\n```\nAfter prose.\n"
        updated = islands.replace_fenced_island(note, key, rendered)
        assert note.split("After prose.")[0] in updated
        assert "After prose." in updated
        assert islands.replace_fenced_island(updated, key, rendered) == updated
        changed = islands.replace_fenced_island(updated, key, fn({**record, "why": "A new reason."})
                                                 if key == "program_pause" else rendered)
        assert "unrelated:\n  text: Keep this exact sibling." in changed
    paused = yaml_body(islands.render_program_pause(records["program_pause"]))["program_pause"]
    assert paused["by"] == "Dan" and paused["why"] == records["program_pause"]["why"]
