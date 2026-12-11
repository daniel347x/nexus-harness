"""The digest, retired by W2-C (contract [ap:8VYPIQ] §6.4, from W2-B's retirement): ``digest.add`` is a no-op
returning 0 and queues no ``sb_digest`` row (the table is dropped at W2-C); ``Digest.attach``/``prepare``/``take``
stay safe no-ops for the callers that still inject them.
"""
from __future__ import annotations

from engine.msg import Mail
from engine.store import Store
from engine.switchboard import digest

T0 = 1_900_000_000.0
P = "[ap:PROG01]"


def test_add_queues_nothing_and_returns_zero():
    store = Store.memory()
    Mail.ensure(store)
    assert digest.add(store, P, "a keyed line that is never queued", held=True, now=T0, key="u2:return:1") == 0
    assert digest.add(store, P, "a plain line", now=T0 + 1) == 0
    assert store.read("SELECT * FROM msg_messages") == []


def test_attach_prepare_and_take_are_safe_noops():
    store = Store.memory()
    message = "From your Conductor, not Dan · since you last looked: one line"
    said, taker = digest.Digest(store).attach("session:S1", message)
    assert said == message and taker("delivered", "msg-1") == 0        # the message unchanged, nothing taken
    assert digest.Digest(store).prepare("session:S1", message) == {"message": message, "digest_ids": []}
    assert digest.Digest(store).take([1], "delivered", "msg-1") == 0


def _live_board(store):
    """The Switchboard on a real mailbox at the live cutover: P1's one gate, flipped the acceptance way."""
    from engine.switchboard import Switchboard
    Mail.ensure(store)
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    sb = Switchboard(store)
    sb.mail = Mail(store)
    return sb


def test_queue_note_enqueues_one_idempotent_with_next_note():
    """P4's replacement: the Switchboard's own line is a real note/with_next Mail row, once per key, no digest row."""
    store = Store.memory()
    sb = _live_board(store)
    first = sb._queue_note(P, "a Switchboard line", key="sb:probe:1", about="probe", now=T0)
    again = sb._queue_note(P, "a Switchboard line", key="sb:probe:1", about="probe", now=T0)
    assert first > 0 and again == first
    row, = store.read("SELECT * FROM msg_messages")
    assert (row["id"], row["kind"], row["when"], row["recipient"], row["program"], row["about"],
            row["wake_landed"]) == (first, "note", "with_next", f"program:{P}", P, "probe", 0)


def test_tell_off_switch_queues_a_with_next_note_through_the_injected_mail():
    """The off switch's line is a real note/with_next row, not a digest line that returns 0."""
    store = Store.memory()
    sb = _live_board(store)
    got = sb.returns._tell(P, "The scheduled start could not run.", event=7, rule="probe", key="u2:probe:1", now=T0)
    row, = store.read("SELECT * FROM msg_messages")
    assert got["queued"] == row["id"] and row["kind"] == "note" and row["when"] == "with_next"
    assert row["recipient"] == f"program:{P}" and row["key"] == "u2:probe:1"


def test_fork_delta_queues_a_with_next_note_through_the_injected_mail(monkeypatch):
    """The fork lane's one mechanical delta is a real note/with_next row under its fork key."""
    import engine.switchboard.conductor_forks as forks
    store = Store.memory()
    sb = _live_board(store)
    monkeypatch.setattr(forks, "_row", lambda store, action_id: None)
    row = {"id": 9, "program": P, "evidence": {
        "control": {"page": "[ap:PAGE01]", "attempt": 1, "decided": "3", "wake": "delivered"},
        "operation_receipt": {"outcome": "done", "operation": "op-1"},
        "returns": [{"return_id": "R-1"}], "started": ["[ap:WORK01]"]}}
    did = forks.ForkLane(sb)._publish_delta(row)
    msg, = store.read("SELECT * FROM msg_messages")
    assert did == msg["id"] and msg["key"] == "fork:9:delta" and msg["kind"] == "note"
    assert msg["when"] == "with_next" and msg["recipient"] == f"program:{P}"
