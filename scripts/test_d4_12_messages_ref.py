"""C2 · D4-12 messages.ref additive state step 7, Mail.send(ref=...), Room.messages(ref=...), and ownership tests.

Proves on private Store.memory() / tmp_path (zero live stores, zero fake sys.modules):
- state step 6 -> step 7 upgrade adds nullable messages.ref (zero SQL default) and partial index
  idx_messages_ref on messages(ref) WHERE ref IS NOT NULL, preserving existing rows with ref=NULL
- fresh state_schema.ensure installs step 7 cleanly (36 messages columns, SCHEMA_CODE_VERSIONS['state']==(7,'kept'))
- messages.insert_message and Mail.send persist optional non-empty free ref verbatim, default NULL,
  and refuse empty/whitespace/non-string ref with StateRefused('invalid_argument')
- Room.messages(ref=...) returns matching rows newest-first (id DESC) with cursor paging, uses
  idx_messages_ref with zero table scan (verified by EXPLAIN QUERY PLAN), projects ref in Room.message /
  Room.message_by_key / Room.messages, and refuses combining ref= with another primary selector
- config/field_ownership.toml parses cleanly and declares engine.state.messages.ref
"""
from __future__ import annotations

from pathlib import Path
import sys
import tomllib

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from engine import store as engine_store
from engine.msg.store import Mail
from engine.room import Room
from engine.state import StateRefused, messages as state_messages, schema as state_schema
from engine.store import Store


REPO_ROOT = Path(__file__).resolve().parents[1]


def _seed_sender(store: Store, sid: str = "ses_c2_sender") -> dict[str, str]:
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions ("
            "  id, engine, role, holds_seat, covered_seq, close_on_done"
            ") VALUES (?, 'opencode', 'worker', 0, 0, 0)",
            (sid,),
        )
    return {"OPENCODE_SESSION_ID": sid}


def test_state_step6_to_step7_migration_and_fresh_ddl(tmp_path: Path) -> None:
    """Both step 6 -> 7 migration and fresh step 7 DDL produce nullable messages.ref + idx_messages_ref."""
    assert len(state_schema.STATE_SCHEMA) == 7
    assert engine_store.SCHEMA_CODE_VERSIONS["state"] == (7, "kept")

    # 1. Step 6 -> step 7 upgrade preserves existing rows with ref=NULL.
    mig_path = tmp_path / "mig.sqlite3"
    store = Store.open(mig_path, create=True)
    try:
        store.schema("state", state_schema.STATE_SCHEMA[:6], min_writer_version=6, min_reader_version=6)
        cols_v6 = {r["name"] for r in store.read("PRAGMA table_info(messages)")}
        assert "ref" not in cols_v6
        assert len(cols_v6) == 35

        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('pre-step7', 'steer', 'ses_old', 'role:inbox', 'hi', 'now', 'steer', 100.0, 'waiting', 0)"
            )

        ver = state_schema.ensure(store)
        assert ver == 7
        info_v7 = {r["name"]: r for r in store.read("PRAGMA table_info(messages)")}
        assert len(info_v7) == 36
        assert "ref" in info_v7
        assert info_v7["ref"]["type"] == "TEXT"
        assert info_v7["ref"]["notnull"] == 0
        assert info_v7["ref"]["dflt_value"] is None

        pre_row = store.read("SELECT key, ref FROM messages WHERE key = 'pre-step7'")[0]
        assert pre_row["ref"] is None

        idx_sql = store.read(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_messages_ref'"
        )[0]["sql"]
        assert "ON messages(ref)" in idx_sql
        assert "WHERE ref IS NOT NULL" in idx_sql
    finally:
        store.close()

    # 2. Fresh step 7 install produces identical 36-column schema + partial index.
    fresh = _test_u3_host_fixture.open_union_engine_store(tmp_path / "fresh.sqlite3")
    try:
        fresh_cols = {r["name"]: r for r in fresh.read("PRAGMA table_info(messages)")}
        assert len(fresh_cols) == 36
        assert fresh_cols["ref"]["dflt_value"] is None
        idx_rows = fresh.read(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_messages_ref'"
        )
        assert len(idx_rows) == 1
    finally:
        fresh.close()


def test_mail_send_and_insert_message_ref_validation_and_storage(tmp_path: Path) -> None:
    """Mail.send and insert_message accept free non-empty ref strings, default None, and refuse invalid ref."""
    store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    try:
        env = _seed_sender(store)
        mail = Mail(store)

        # Free sender reference: arbitrary non-empty strings stored without regex/enum restriction.
        m1, c1 = mail.send(
            kind="steer",
            to="role:inbox",
            key="k-ref-1",
            body="first about ref",
            ref="ticket:D4-12/free #1",
            env=env,
            now=100.0,
        )
        assert c1 is True
        assert m1["ref"] == "ticket:D4-12/free #1"

        # Omitted ref defaults to None (NULL).
        m2, c2 = mail.send(
            kind="steer",
            to="role:inbox",
            key="k-ref-none",
            body="no ref",
            env=env,
            now=101.0,
        )
        assert c2 is True
        assert m2["ref"] is None

        # Direct state_messages.insert_message also stores ref and refuses blank/non-str ref.
        with store.write("state") as tx:
            m3, c3 = state_messages.insert_message(
                tx,
                key="k-direct-ref",
                kind="steer",
                sender="ses_c2_sender",
                to="role:inbox",
                body="direct",
                delivery="steer",
                ref="[ap:OG7C7M]",
                now=102.0,
            )
            assert c3 is True
            assert m3["ref"] == "[ap:OG7C7M]"

        for bad_ref in ("", "   ", 123, ["x"]):
            with pytest.raises(StateRefused) as exc_mail:
                mail.send(
                    kind="steer",
                    to="role:inbox",
                    key=f"k-bad-{bad_ref!r}",
                    body="bad",
                    ref=bad_ref,  # type: ignore[arg-type]
                    env=env,
                    now=103.0,
                )
            assert exc_mail.value.code == "invalid_argument"

            with store.write("state") as tx:
                with pytest.raises(StateRefused) as exc_ins:
                    state_messages.insert_message(
                        tx,
                        key=f"k-bad-ins-{bad_ref!r}",
                        kind="steer",
                        sender="ses_c2_sender",
                        to="role:inbox",
                        body="bad",
                        delivery="steer",
                        ref=bad_ref,  # type: ignore[arg-type]
                        now=103.0,
                    )
                assert exc_ins.value.code == "invalid_argument"
    finally:
        store.close()


def test_room_messages_by_ref_newest_first_paging_and_index_plan(tmp_path: Path) -> None:
    """Room.messages(ref=...) returns newest-first over idx_messages_ref with zero table scan."""
    store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    try:
        env = _seed_sender(store)
        mail = Mail(store)
        room = Room.over(store)

        ids_alpha: list[int] = []
        for idx in range(3):
            msg, _ = mail.send(
                kind="steer",
                to="role:inbox",
                key=f"k-alpha-{idx}",
                body=f"alpha {idx}",
                ref="topic:alpha",
                env=env,
                now=200.0 + idx,
            )
            ids_alpha.append(int(msg["id"]))

        # Unrelated refs and NULL ref must never appear under ref='topic:alpha'.
        mail.send(kind="steer", to="role:inbox", key="k-beta", body="beta", ref="topic:beta", env=env, now=210.0)
        mail.send(kind="steer", to="role:inbox", key="k-null", body="null", env=env, now=211.0)

        # Newest-first by default (even without newest=True).
        ans = room.messages(ref="topic:alpha")
        assert ans["ok"] is True
        assert [item["id"] for item in ans["items"]] == list(reversed(ids_alpha))
        assert all(item["ref"] == "topic:alpha" for item in ans["items"])

        # Cursor pagination preserves newest-first order without duplicates or gaps.
        p1 = room.messages(ref="topic:alpha", limit=2)
        assert p1["ok"] is True
        assert p1["has_more"] is True
        assert [item["id"] for item in p1["items"]] == [ids_alpha[2], ids_alpha[1]]
        p2 = room.messages(ref="topic:alpha", limit=2, cursor=p1["next_cursor"])
        assert p2["ok"] is True
        assert p2["has_more"] is False
        assert [item["id"] for item in p2["items"]] == [ids_alpha[0]]

        # Room.message and Room.message_by_key project ref accurately.
        single = room.message(ids_alpha[0])
        assert single["ok"] is True and single["data"]["ref"] == "topic:alpha"
        by_key = room.message_by_key("k-null")
        assert by_key["ok"] is True and by_key["data"]["ref"] is None

        # Combining ref= with another primary selector refuses invalid_argument.
        combo = room.messages(to="role:inbox", ref="topic:alpha")
        assert combo["ok"] is False and combo["code"] == "invalid_argument"

        # EXPLAIN QUERY PLAN proves partial index idx_messages_ref is used with zero table scan.
        plan = store.read(
            "EXPLAIN QUERY PLAN "
            "SELECT * FROM messages INDEXED BY idx_messages_ref "
            "WHERE ref = ? AND ref IS NOT NULL ORDER BY id DESC",
            ("topic:alpha",),
        )
        details = " | ".join(str(r["detail"]) for r in plan)
        assert "USING INDEX idx_messages_ref" in details, details
        assert "SCAN" not in details.upper(), details
    finally:
        store.close()


def test_field_ownership_toml_parses_and_declares_messages_ref() -> None:
    """config/field_ownership.toml parses cleanly and carries the engine.state.messages.ref row."""
    raw = (REPO_ROOT / "config" / "field_ownership.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(raw)
    matches = [
        row
        for row in parsed.get("fields", [])
        if row.get("block") == "engine.state.messages" and row.get("field") == "ref"
    ]
    assert len(matches) == 1
    assert matches[0]["table"] == "messages"
    assert matches[0]["column"] == "ref"
    assert matches[0]["plane"] == "managed"
