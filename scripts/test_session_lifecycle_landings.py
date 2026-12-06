"""U6 of [ap:E7O4O0] rev 1.1, sections 3.1–3.2 and 8.1.

Pin the missing episode attribution in Program Core, not the proposed fix:
Neon's collection rejects the previous input's Result on a reused socket;
the real Program Core socket reader still calls that same note done.
"""
import pytest

import oc_agy
from engine.meta import Meta, _Plan, index, rules
from engine.meta.feeds import MemoryRecords
from engine.store import Store


SOCKET = "[ap:U6SOCK]"
OLD = "00000000-0000-4000-8000-000000000011"
NEW = "00000000-0000-4000-8000-000000000012"
AGY = "agy-00000000-0000-4000-8000-000000000013"


def test_u6_neon_collection_rejects_previous_input_result_on_same_socket():
    old_boundary = oc_agy.result_boundary(AGY, SOCKET, OLD)
    note = "The socket task.\n\n## Result\n" + old_boundary["marker"] + "\nThe older assignment landed.\n"
    record = {"execution_id": AGY, "socket": SOCKET, "phase": "done", "last_input_uuid": OLD,
              "last_input_result_boundary": old_boundary, "delivery": {"required_incomplete": False}}
    read = lambda socket: note if socket == SOCKET else pytest.fail("Unexpected socket")
    assert oc_agy.collection(record, read=read)[0] == 0
    # New input, same session and note, with a valid boundary for the new episode.
    record.update(last_input_uuid=NEW, last_input_result_boundary=oc_agy.result_boundary(AGY, SOCKET, NEW))
    code, why = oc_agy.collection(record, read=read)
    assert code == oc_agy.EXIT_ATTENTION
    assert "without a Result attributed" in why


@pytest.mark.parametrize("backend,sid", [
    ("claude", "cc-00000000-0000-4000-8000-000000000014"),
    ("opencode", "ses_lifecycle_landing"),
    ("antigravity", AGY),
])
def test_u6_program_core_keeps_old_result_done_after_new_input(backend, sid):
    # Even an attributed old report is not compared with the indexed newest input.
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
            assert (leg["status"], leg["heading"], leg["worker"]) == ("done", "## Result", sid)
            assert rules.leg_status(note, started=True) == ("done", "## Result")
        assert index.session(store, sid)["last_input"] == NEW
        assert records.sockets[SOCKET]["note"] == note
        assert records.reads == 2
        # Section 3.2 proposes an episode and a note revision in the leg row.
        # Today's persisted row keeps the heading observation, not either proof.
        assert leg["landed_at"] == 1.0
        assert "message_uuid" not in leg and "note_revision" not in leg
    finally:
        store.close()
