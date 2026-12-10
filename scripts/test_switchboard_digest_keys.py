"""The digest, retired by W2-B P4 (contract [ap:YTGG90] §5.2, superseded by [ap:LUX62J] §4.1): ``digest.add`` is a
no-op returning 0 and queues no ``sb_digest`` row; ``Digest.attach``/``prepare``/``take`` stay safe no-ops for the
callers that still inject them, and ``sb_digest`` itself stays intact — readable, never written on a send path —
until W2-C drops it.
"""
from __future__ import annotations

from engine.store import Store
from engine.switchboard import digest

T0 = 1_900_000_000.0
P = "[ap:PROG01]"


def old_row(store) -> int:
    """One row written the way the pre-W2-B build wrote it: the table is still there, for W2-C to drop."""
    with store.write("sb") as tx:
        return int(tx.execute("INSERT INTO sb_digest(program, at, text, held) VALUES (?,?,?,?)",
                              (P, T0, "an old line", 0)).lastrowid)


def test_add_queues_nothing_and_returns_zero():
    store = Store.memory()
    digest.ensure(store)
    assert digest.add(store, P, "a keyed line that is never queued", held=True, now=T0, key="u2:return:1") == 0
    assert digest.add(store, P, "a plain line", now=T0 + 1) == 0
    assert store.read("SELECT * FROM sb_digest") == []


def test_attach_prepare_and_take_are_safe_noops_over_the_kept_table():
    store = Store.memory()
    digest.ensure(store)
    kept = old_row(store)
    message = "From your Conductor, not Dan · since you last looked: one line"
    said, taker = digest.Digest(store).attach("session:S1", message)
    assert said == message and taker("delivered", "msg-1") == 0        # the message unchanged, nothing taken
    assert digest.Digest(store).prepare("session:S1", message) == {"message": message, "digest_ids": []}
    assert digest.Digest(store).take([kept], "delivered", "msg-1") == 0
    rows = store.read("SELECT * FROM sb_digest")
    assert [r["id"] for r in rows] == [kept] and rows[0]["taken_key"] is None
    assert [r["id"] for r in digest.queued(store, P)] == [kept]        # read-safe, still queued for W2-C
