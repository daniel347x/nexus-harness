"""U6 of [ap:E7O4O0] rev 1.1, sections 3.1–3.2 and 8.1.

Neon's collection rejects the previous input's Result on a reused socket. The
Program Core half pinned the missing attribution (the reader called that same
note done after a new input); flipped on purpose by U05 ([ap:DJYJQ4]), it now
asserts section 3.2's attributed landing: the leg row keeps the episode its
Result names and the note's revision, and an earlier episode's Result no longer
lands the socket once a newer input is its current episode.
"""
import pytest

import oc_agy
import oc_landing
from engine.meta import Meta, _Plan, index, rules
from engine.meta.feeds import MemoryRecords
from engine.store import Store


SOCKET = "[ap:U6SOCK]"
OLD = "00000000-0000-4000-8000-000000000011"
NEW = "00000000-0000-4000-8000-000000000012"
AGY = "agy-00000000-0000-4000-8000-000000000013"


def test_u6_neon_collection_rejects_previous_input_result_on_same_socket():
    old_boundary = oc_landing.result_boundary(AGY, SOCKET, OLD)
    note = "The socket task.\n\n## Result\n" + old_boundary["marker"] + "\nThe older assignment landed.\n"
    record = {"execution_id": AGY, "socket": SOCKET, "phase": "done", "last_input_uuid": OLD,
              "last_input_result_boundary": old_boundary, "delivery": {"required_incomplete": False}}
    read = lambda socket: note if socket == SOCKET else pytest.fail("Unexpected socket")
    assert oc_agy.collection(record, read=read)[0] == 0
    # New input, same session and note, with a valid boundary for the new episode.
    record.update(last_input_uuid=NEW, last_input_result_boundary=oc_landing.result_boundary(AGY, SOCKET, NEW))
    code, why = oc_agy.collection(record, read=read)
    assert code == oc_agy.EXIT_ATTENTION
    assert "without a Result attributed" in why


@pytest.mark.parametrize("backend,sid", [
    ("claude", "cc-00000000-0000-4000-8000-000000000014"),
    ("opencode", "ses_lifecycle_landing"),
    ("antigravity", AGY),
])
def test_u6_program_core_attributes_the_old_result_and_reopens_after_new_input(backend, sid):
    # An attributed old report is compared with the socket's current episode (its newest input).
    note = ("The socket task.\n\n## Result\nexecution_id: " + sid +
            "\nmessage_uuid: " + OLD + "\n\nThe older assignment landed.\n")
    records = MemoryRecords()
    records.sockets[SOCKET] = {"id": "fixture-socket-node", "name": "A reused socket", "note": note}
    store = Store.memory()
    try:
        index.ensure(store)
        meta = Meta(store, feeds={"records": records})
        for at, mid in ((1.0, OLD), (2.0, NEW)):
            with store.write("meta") as tx:
                index.put_sessions(tx, [{"id": sid, "backend": backend, "socket": "U6SOCK",
                                        "created": 0, "phase": "running", "last_input": mid,
                                        "facts": {"last_input_uuid": mid}}])
            plan = _Plan()
            assert meta._read_socket(SOCKET, plan, at)
            if SOCKET in plan.legs:
                with store.write("meta") as tx:
                    index.put_leg(tx, plan.legs[SOCKET])
            leg = index.leg(store, SOCKET)
            # Section 3.2: OLD's Result lands OLD's episode; once NEW is current it is an earlier episode's.
            expected = ("done", "## Result", sid) if mid == OLD else ("running", None, sid)
            assert (leg["status"], leg["heading"], leg["worker"]) == expected
            assert rules.leg_status(note, started=True) == ("done", "## Result")   # the heading grammar is unchanged
            assert (leg["execution_id"], leg["message_uuid"], leg["attributed"]) == (sid, OLD, "named")
            assert leg["note_revision"] == rules.note_revision(note)
        assert index.session(store, sid)["last_input"] == NEW
        assert records.sockets[SOCKET]["note"] == note
        assert records.reads == 2
        # The leg is open again: no landing time while its current episode's Result is owed.
        assert leg["landed_at"] is None and leg["marker"] == "2:## Result"
    finally:
        store.close()
