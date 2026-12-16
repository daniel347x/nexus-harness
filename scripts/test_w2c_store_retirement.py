"""Immutable W2-C P1 acceptance, contract 8VYPIQ rev 2, sections 6.1 and 9.1.

The helpers in this file also build the historical database for the other four
acceptance files. They create data, not replacement production modules. Every
database is an ext4 Store file and every native endpoint stays offline.
"""
from __future__ import annotations

from contextlib import contextmanager
import inspect
import hashlib
import json
import sqlite3
from types import SimpleNamespace as NS

import pytest

from engine.msg import Mail
from engine.store import FILE_NAME, Store, StoreError, WriteRefused


PROGRAM = "[ap:W2C001]"
T0 = 1_800_000_000.0
SESSIONS = {
    "claude": "cc-11111111-2222-4333-8444-555555555555",
    "opencode": "ses_w2c000000000000001",
    "antigravity": "agy-11111111-2222-4333-8444-555555555555",
}
RETIRED = frozenset({"desk_deliveries", "seats_deliveries", "sb_digest"})


class InterruptedCutover(BaseException):
    """An injected interruption, never a simulated successful cutover."""


def rows(store, sql, args=()):
    return [dict(row) for row in store.read(sql, args)]


def tables(store):
    return {row["name"] for row in store.read("SELECT name FROM sqlite_master WHERE type='table'")}


def snapshot(store):
    """All committed logical rows and DDL, including counters and once history."""
    return {
        "schema": [tuple(row) for row in store.read(
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
        )],
        "rows": {name: [tuple(row) for row in store.read(f'SELECT * FROM "{name}" ORDER BY rowid')]
                 for name in sorted(tables(store))},
    }


@contextmanager
def private_store(tmp_path, monkeypatch, name="store"):
    path = tmp_path / name / FILE_NAME
    monkeypatch.setenv("OC_ENGINE_DIR", str(path.parent))
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    with Store.open(path, create=True) as store:
        Mail.ensure(store)
        yield store


def legacy_schema(store):
    """The shipped first Desk step and the two old table layouts, before cleanup."""
    from engine.desk.schema import DESK_SCHEMA

    store.schema("desk", DESK_SCHEMA[:1])
    with store.write("desk") as tx:
        for key, value, text in (
            ("cutover_state", 1, "live"), ("cutover_phase", 4, "live"),
            ("store_id", 1, "w2c-fixture-store"), ("ruling_seq", 0, "0" * 64),
            ("ruling_chain_hash", 0, "0" * 64),
        ):
            tx.execute("INSERT OR IGNORE INTO desk_counters VALUES (?,?,?,?)",
                       (key, value, text, int(T0 * 1000)))
        tx.execute("INSERT OR IGNORE INTO desk_modes VALUES ('default','[1, 2]','auto','fixture',?)",
                   (int(T0 * 1000),))
    store.schema("seats.deliveries", (
        ("CREATE TABLE IF NOT EXISTS seats_deliveries("
         "id INTEGER PRIMARY KEY AUTOINCREMENT,key TEXT NOT NULL,address TEXT NOT NULL,"
         "role TEXT,tenure INTEGER,session TEXT,sender TEXT,kind TEXT,class TEXT NOT NULL,"
         "text TEXT NOT NULL,created_at REAL NOT NULL,state TEXT NOT NULL,detail TEXT)",
         "CREATE INDEX IF NOT EXISTS seats_deliveries_key ON seats_deliveries(key)"),
        ("CREATE INDEX IF NOT EXISTS seats_deliveries_created_at ON seats_deliveries(created_at)",),
    ))
    store.schema("sb.digest", (
        ("CREATE TABLE IF NOT EXISTS sb_digest("
         "id INTEGER PRIMARY KEY AUTOINCREMENT,program TEXT NOT NULL,at REAL NOT NULL,"
         "text TEXT NOT NULL,held INTEGER NOT NULL DEFAULT 0,taken_key TEXT,taken_at REAL)",
         "CREATE INDEX IF NOT EXISTS sb_digest_open ON sb_digest(program) WHERE taken_key IS NULL"),
        ("ALTER TABLE sb_digest ADD COLUMN source_key TEXT",
         "CREATE UNIQUE INDEX sb_digest_source_key ON sb_digest(source_key) WHERE source_key IS NOT NULL"),
    ))


def seed_delivery(store, label, *, state="pending", legacy=0, bound=False,
                  session=None, valid=True, outcome="settled", kind="ruling_to_program",
                  receipt=None):
    """Seed the real pre-cutover Desk partition, with distinct item and sequence keys."""
    run = f"DK-W2C-{label}"
    ruling = None if kind == "card_notice" else f"DR-W2C-{label}"
    key = f"delivery:{label}"
    at_ms = int((T0 - 100) * 1000)
    sequence = store.read("SELECT COALESCE(MAX(updated_seq),0)+1 FROM desk_rulings")[0][0]
    native_id = f"msg_{label.replace('-', '_')}" if bound else None
    dispatched_session = session if session is not None else SESSIONS["opencode"] if bound else None
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_runs(run_id,state,started_at_ms,finished_at_ms,"
                   "card_notice_delivery_key) VALUES (?,?,?,?,?)",
                   # card_notice_delivery_key stays NULL here too: desk_runs and desk_deliveries reference each
                   # other, so the parent row is written below and the link set after it.
                   (run, "finished", at_ms, at_ms + 1000, None))
        if ruling is not None:
            tx.execute(
                "INSERT INTO desk_rulings(ruling_id,run_id,item_ref,program_ap,outcome,state,"
                "written_at_ms,written_day,delivery_key,delivery_state,legacy_imported,"
                "updated_seq,updated_at_ms,authority_actor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                # delivery_key stays NULL here: desk_rulings and desk_deliveries reference each other and SQLite
                # enforces a foreign key immediately, so the parent row is written below and the link set after it.
                (ruling, run, f"item:{label}", PROGRAM, outcome, "active" if valid else "wiped",
                 at_ms, "2027-01-15", None, state, legacy, sequence, at_ms, "desk"),
            )
            tx.execute("INSERT INTO desk_ruling_bodies(ruling_id,title,question,ruling_text,"
                       "recommend,extra_json) VALUES (?,?,?,?,?,?)",
                       (ruling, f"Ruling {label}", "Keep the existing behavior.",
                        f"Exact ruling body for {label}.", "Proceed.", "{}"))
            tx.execute("INSERT INTO desk_run_items(run_id,item_ref,program_ap,accepted,ruling_id)"
                       " VALUES (?,?,?,?,?)", (run, f"item:{label}", PROGRAM, 1, ruling))
            # Keep the historical sequence witness internally coherent. The
            # future mirror must allocate beyond, not collide with, these rows.
            chain = hashlib.sha256(f"{sequence}:{ruling}".encode()).hexdigest()
            tx.execute("INSERT INTO desk_seq_log VALUES (?,?)", (sequence, chain))
            tx.execute("UPDATE desk_counters SET value=?,text_value=?,updated_at_ms=? WHERE key='ruling_seq'",
                       (sequence, chain, at_ms))
            tx.execute("UPDATE desk_counters SET text_value=?,updated_at_ms=? WHERE key='ruling_chain_hash'",
                       (chain, at_ms))
        tx.execute(
            "INSERT INTO desk_deliveries(delivery_key,run_id,ruling_id,kind,route_kind,"
            "target_address,fallback_program,message_text,state,legacy_imported,"
            "dispatched_session,dispatched_backend,dispatched_message_id,dispatched_at_ms,"
            "settled_at_ms,receipt_text,created_at_ms,updated_at_ms) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, run, ruling, kind, "direct_steer", f"session:{SESSIONS['opencode']}",
             PROGRAM, f"Exact ruling body for {label}.", state, legacy, dispatched_session,
             "opencode" if dispatched_session else None, native_id,
             at_ms + 2000 if dispatched_session or bound else None,
             at_ms + 3000 if state in ("delivered", "queued", "logged", "superseded", "resolved_legacy") else None,
             json.dumps(receipt) if receipt is not None else None, at_ms, at_ms + 3000),
        )
        if ruling is not None:
            tx.execute("UPDATE desk_rulings SET delivery_key=? WHERE ruling_id=?", (key, ruling))
        else:
            tx.execute("UPDATE desk_runs SET card_notice_delivery_key=? WHERE run_id=?", (key, run))
    return NS(key=key, ruling=ruling, run=run, native_id=native_id, session=dispatched_session,
              created=(at_ms / 1000.0), settled=(at_ms + 3000) / 1000.0)


def foreign_keys(store):
    # This is read-only introspection through the Store's trusted statement
    # owner, not a new raw connection or a weakened authorizer.
    return [tuple(row) for row in store._run("PRAGMA foreign_key_check").fetchall()]


def test_drop_retired_tables_allowlist_and_authorizer_intact(tmp_path, monkeypatch):
    import engine.msg as msg
    import engine.msg.vocab as vocab
    import engine.store as store_module

    with private_store(tmp_path, monkeypatch) as store:
        legacy_schema(store)
        drop = store.drop_retired_tables  # The precise missing P1 surface at the base pin.
        assert store_module.RETIRED_TABLES == RETIRED
        assert store_module.RETIRED_SCHEMA_NAMES == frozenset({"seats.deliveries", "sb.digest"})
        assert sqlite3.SQLITE_DROP_TABLE not in store_module._WRITES
        assert sqlite3.SQLITE_DROP_INDEX not in store_module._WRITES
        for forbidden in ("msg_messages", "meta_sessions", "desk_runs", 'sb_digest"; DROP TABLE msg_messages;--'):
            before = snapshot(store)
            with pytest.raises(WriteRefused):
                drop(["sb_digest", forbidden])
            assert snapshot(store) == before
        with pytest.raises(WriteRefused):
            drop(["sb_digest"], schema_names=["msg"])
        with pytest.raises(WriteRefused):
            with store.write("msg") as tx:
                tx.execute("DROP TABLE msg_messages")
        with pytest.raises(WriteRefused):
            with store.write("msg") as tx:
                tx.execute("DROP INDEX msg_messages_program")
        with pytest.raises(WriteRefused):
            with store.write("msg") as tx:
                tx.execute("DELETE FROM desk_counters")
        with pytest.raises(WriteRefused):
            store.read("UPDATE msg_counters SET value=1")
        with Store.reader(store.path) as reader:
            with pytest.raises(WriteRefused):
                reader.drop_retired_tables(["sb_digest"])

        # F-3: a real dangling child prevents a partial drop; every requested
        # table, schema version and counter must roll back together.
        store.schema("msg.retirement_fixture", (
            "CREATE TABLE msg_retirement_child(id INTEGER PRIMARY KEY,"
            "parent INTEGER REFERENCES seats_deliveries(id))",
        ))
        with store.write("seats") as tx:
            tx.execute("INSERT INTO seats_deliveries(key,address,class,text,created_at,state)"
                       " VALUES ('history','role:primary','record','Old transport history',?,'delivered')", (T0,))
        with store.write("msg") as tx:
            tx.execute("INSERT INTO msg_retirement_child VALUES (1,1)")
        before = snapshot(store)
        with pytest.raises((StoreError, sqlite3.IntegrityError)) as refused:   # the DROP itself may raise the FK
            drop(sorted(RETIRED), schema_names=["seats.deliveries", "sb.digest"])
        assert "foreign" in str(refused.value).lower()
        assert snapshot(store) == before
        with store.write("msg") as tx:
            tx.execute("DELETE FROM msg_retirement_child")
        assert drop(sorted(RETIRED), schema_names=["seats.deliveries", "sb.digest"]) == sorted(RETIRED)
        assert not (RETIRED & tables(store))
        assert not store.read("SELECT * FROM engine_schema WHERE name IN ('seats.deliveries','sb.digest')")
        assert not ({"seats.deliveries", "sb.digest"} & set(store._versions))
        assert drop(sorted(RETIRED), schema_names=["seats.deliveries", "sb.digest"]) == []
        assert foreign_keys(store) == []

        blocked = vocab.CutoverBlocked
        assert issubclass(blocked, msg.MailError)
        # P1 owns the vocabulary; P2 owns its public package re-export.
        with store.write("msg") as tx:
            for key in ("cutover_phase", "cutover_run_id", "cutover_flipped_at", "cutover_census_sha256"):
                tx.execute("INSERT OR REPLACE INTO msg_counters VALUES (?,1,'fixture',?)", (key, T0))
            tx.execute("UPDATE msg_counters SET value=1,text_value='live' WHERE key='cutover_state'")
        counters = rows(store, "SELECT * FROM msg_counters ORDER BY key")
        Mail.ensure(store)
        assert rows(store, "SELECT * FROM msg_counters ORDER BY key") == counters


def test_desk_fk_cleanup_preserves_rows_and_foreign_key_check(tmp_path, monkeypatch):
    from engine.desk import schema

    with private_store(tmp_path, monkeypatch) as store:
        legacy_schema(store)
        notice = seed_delivery(store, "card", kind="card_notice", state="delivered", bound=True)
        ruling = seed_delivery(store, "ruling", state="delivered", bound=True)
        other = seed_delivery(store, "another-ruling", state="delivered", bound=True)
        before = {table: rows(store, f"SELECT * FROM {table} ORDER BY rowid")
                  for table in ("desk_runs", "desk_rulings", "desk_run_items", "desk_ruling_bodies")}
        def index_shapes():
            result = {}
            for table in ("desk_runs", "desk_rulings"):
                for index in store.read(f"PRAGMA index_list({table})"):
                    result[index["name"]] = (
                        index["unique"], index["partial"],
                        tuple(row["name"] for row in store.read(f'PRAGMA index_info("{index["name"]}")')),
                    )
            return result

        indices = index_shapes()

        schema.ensure(store)
        ddl = rows(store, "SELECT name,sql FROM sqlite_master WHERE name IN ('desk_runs','desk_rulings')")
        assert all("desk_deliveries" not in row["sql"] for row in ddl), (
            "P1 must remove both obsolete Desk foreign keys before table retirement"
        )
        assert callable(store.rebuild_table_drop_fk)
        with pytest.raises(WriteRefused):
            store.rebuild_table_drop_fk("msg_messages", "CREATE TABLE msg_messages(id INTEGER)", [])
        for table in before:
            assert rows(store, f"SELECT * FROM {table} ORDER BY rowid") == before[table]
        assert index_shapes() == indices
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("desk") as tx:
                tx.execute("UPDATE desk_rulings SET delivery_key=? WHERE ruling_id=?",
                           (ruling.key, other.ruling))
        store._run("PRAGMA foreign_keys=ON")
        assert store.drop_retired_tables(["desk_deliveries"]) == ["desk_deliveries"]
        assert foreign_keys(store) == []
        assert rows(store, "SELECT card_notice_delivery_key FROM desk_runs WHERE run_id=?", (notice.run,))[0] == {
            "card_notice_delivery_key": notice.key,
        }
        assert rows(store, "SELECT delivery_key FROM desk_rulings WHERE ruling_id=?", (ruling.ruling,))[0] == {
            "delivery_key": ruling.key,
        }
        schema.ensure(store)
        assert foreign_keys(store) == []

    # F-1: interrupt after a real destructive statement, not before the helper.
    with private_store(tmp_path, monkeypatch, "interrupted-rebuild") as store:
        legacy_schema(store)
        seed_delivery(store, "interrupted", state="delivered", bound=True)
        before = {table: rows(store, f"SELECT * FROM {table}") for table in ("desk_runs", "desk_rulings")}
        original, reached = store._run, []

        def interrupt(sql, args=()):
            result = original(sql, args)
            words = sql.upper().replace('"', "").split()
            if words[:2] == ["DROP", "TABLE"] and any(name in sql for name in ("desk_runs", "desk_rulings")):
                reached.append(sql)
                raise InterruptedCutover("Interrupted inside the trusted Desk rebuild")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(store, "_run", interrupt)
            with pytest.raises(InterruptedCutover):
                schema.ensure(store)
        assert reached and not store.db.in_transaction
        for table in before:
            assert rows(store, f"SELECT * FROM {table}") == before[table]
        schema.ensure(store)
        assert foreign_keys(store) == []
        assert store.drop_retired_tables(["desk_deliveries"]) == ["desk_deliveries"]


def test_once_cancelled_and_act_guard_kept_on_store(tmp_path, monkeypatch):
    """W6-Engine-Typed P1 restores the caller's read-only ``guard`` on ``Act.intend`` and the ``OnceCancelled`` a
    falsy guard raises (Grok A1), so this test now pins the restoration, and the act lifecycle it always checked."""
    import engine.store as module

    assert hasattr(module, "OnceCancelled") and issubclass(module.OnceCancelled, module.OnceRefused)
    assert "guard" in inspect.signature(module.Act.intend).parameters
    with private_store(tmp_path, monkeypatch) as store:
        with store.once("a cancelled ordinary act") as act:
            with pytest.raises(module.OnceCancelled):
                act.intend({"why": "The caller's guard refused"},
                           owner_module="msg", intent_kind="send",
                           target_key="a cancelled ordinary act", guard=lambda snap: False)
        assert not store.read("SELECT * FROM engine_once WHERE key='a cancelled ordinary act'")
        with store.once("a completed ordinary act") as act:
            act.intend({"session": SESSIONS["claude"], "message_id": "an exact old receipt"},
                       owner_module="msg", intent_kind="send", target_key="a completed ordinary act")
            act.done("delivered", {"confirmed": True})
        with store.once("a completed ordinary act") as act:
            assert act.outcome == "delivered"
        with store.once("a released ordinary act") as act:
            act.intend({"why": "No external effect occurred"},
                       owner_module="msg", intent_kind="send", target_key="a released ordinary act")
            act.release()
        assert not store.read("SELECT * FROM engine_once WHERE key='a released ordinary act'")
        with store.once("a released ordinary act") as act:
            act.intend({"why": "The released key can be used once"},
                       owner_module="msg", intent_kind="send", target_key="a released ordinary act")
            act.done("done", {})
        assert store.intents_pending() == []
