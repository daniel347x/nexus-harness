"""The keyed digest add (contract [ap:YTGG90] §5.2, the queue-publication paragraph): a backwards-compatible optional
``key`` on ``digest.add``, a nullable ``source_key`` on ``sb_digest`` with a unique non-null index. Old calls with no
key keep today's behaviour byte for byte; a keyed repeat returns the existing id and never overwrites its text, held,
at or taken state; distinct keys make distinct rows; a store built under the old schema upgrades in place; and two
separate real connections adding the same key leave one row and both get its id.
"""
from __future__ import annotations

import threading

from engine.store import Store
from engine.switchboard import digest

T0 = 1_900_000_000.0
P, Q = "[ap:PROG01]", "[ap:PROG02]"


def test_a_keyed_repeat_returns_the_first_id_and_never_overwrites_anything():
    store = Store.memory()
    first = digest.add(store, P, "the original line", held=True, now=T0, key="u2:return:1")
    again = digest.add(store, P, "a different text entirely", held=False, now=T0 + 50, key="u2:return:1")
    assert again == first
    row = store.read("SELECT * FROM sb_digest")[0]
    assert row["text"] == "the original line" and row["held"] == 1 and row["at"] == T0
    assert row["taken_key"] is None                                  # the repeat marked nothing
    assert digest.Digest(store).take([first], "delivered", "msg-1") == 1
    still = digest.add(store, Q, "a repeat after the take", key="u2:return:1")
    assert still == first
    row = store.read("SELECT * FROM sb_digest")[0]
    assert row["taken_key"] == "msg-1" and row["text"] == "the original line" and row["held"] == 1
    assert digest.queued(store, P) == []                             # still taken: the repeat queued nothing


def test_distinct_keys_make_distinct_rows_and_key_none_behaves_as_before():
    store = Store.memory()
    k1 = digest.add(store, P, "first keyed line", now=T0, key="u2:a")
    k2 = digest.add(store, P, "second keyed line", held=True, now=T0 + 1, key="u2:b")
    plain = digest.add(store, P, "plain line", now=T0 + 2)           # key=None: today's insert
    assert len({k1, k2, plain}) == 3
    rows = store.read("SELECT id, program, at, text, held, source_key FROM sb_digest ORDER BY id")
    assert [(r["id"], r["at"], r["text"], r["held"], r["source_key"]) for r in rows] == [
        (k1, T0, "first keyed line", 0, "u2:a"), (k2, T0 + 1, "second keyed line", 1, "u2:b"),
        (plain, T0 + 2, "plain line", 0, None)]
    assert [r["program"] for r in rows] == ["[ap:PROG01]"] * 3       # the program handle, normalized as ever
    assert [r["id"] for r in digest.queued(store, P)] == [k1, k2, plain]
    plain2 = digest.add(store, P, "another plain line", now=T0 + 3)
    assert plain2 == 4 and len({plain2, k1, k2}) == 3                # no-key adds never collide with keyed rows


def test_a_store_from_the_old_schema_upgrades_in_place():
    store = Store.memory()
    store.schema(digest.SCHEMA_NAME, digest.SCHEMA[:1])              # the old build's whole schema
    with store.write("sb") as tx:                                    # the old build's add, statement for statement
        old = int(tx.execute("INSERT INTO sb_digest(program, at, text, held) VALUES (?,?,?,?)",
                             ("[ap:PROG01]", T0, "an old line", 0)).lastrowid)
    fresh = digest.add(store, P, "a no-key line after the upgrade", now=T0 + 1)   # ensure() migrates here
    keyed = digest.add(store, P, "a keyed line", now=T0 + 2, key="u2:return:9")
    repeat = digest.add(store, Q, "repeat with another text", key="u2:return:9")  # unique across the table
    assert repeat == keyed
    rows = store.read("SELECT id, source_key FROM sb_digest ORDER BY id")
    assert [(r["id"], r["source_key"]) for r in rows] == [(old, None), (fresh, None), (keyed, "u2:return:9")]
    got = store.read("SELECT version FROM engine_schema WHERE name=?", (digest.SCHEMA_NAME,))[0]["version"]
    assert got == len(digest.SCHEMA)
    n = store.read("SELECT COUNT(*) AS n FROM sqlite_master WHERE type='index' AND name='sb_digest_source_key'")
    assert n[0]["n"] == 1
    assert digest.queued(store, P) and len(digest.queued(store)) == 3   # both no-key rows still queue: nulls aren't keys


def test_two_connections_adding_the_same_key_leave_one_row_and_both_get_its_id():
    a, b = Store.open(), Store.open()                                # two real connections, one store file
    barrier = threading.Barrier(2)
    got: dict = {}

    def go(store, label):
        barrier.wait()
        got[label] = digest.add(store, P, f"the line from {label}", key="u2:return:race", now=T0)

    threads = [threading.Thread(target=go, args=(s, l)) for s, l in ((a, "a"), (b, "b"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert got["a"] == got["b"]                                      # both got the one row's id
    rows = a.read("SELECT * FROM sb_digest")
    assert len(rows) == 1 and rows[0]["id"] == got["a"]
    assert rows[0]["text"] in ("the line from a", "the line from b")   # first write wins, whatever it carried
    assert b.read("SELECT COUNT(*) AS n FROM sb_digest WHERE source_key=?", ("u2:return:race",))[0]["n"] == 1
    a.close()
    b.close()
