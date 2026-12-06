"""The attributed landing ([ap:E7O4O0] §3.2, U05 [ap:DJYJQ4]): Program Core's leg row records the episode a socket's
landing belongs to and the note's revision, and an earlier episode's Result never lands the socket's current episode.
Through the real Meta step on in-memory adapters; the attribution header through ``rules.landing_attribution``."""
from __future__ import annotations

import pytest

from engine.meta import index, rules
from test_engine_meta import C1, P, T0, W1, build, card, socket_name

SOCKET = "[ap:SOCK01]"
NODE = "sock-uuid"
I1, I2, I3 = ("00000000-0000-4000-8000-0000000000a1", "00000000-0000-4000-8000-0000000000a2",
              "00000000-0000-4000-8000-0000000000a3")
LAUNCH = {"v": 1, "kind": "launch", "sender": C1, "sender_kind": "conductor", "socket": SOCKET}
QUESTION = {"v": 1, "kind": "question", "sender": C1, "sender_kind": "conductor"}
FOLLOW_UP = {"v": 1, "kind": "follow-up", "sender": C1, "sender_kind": "conductor", "socket": SOCKET}


def started():
    """A program whose Conductor runs, one leg on SOCK01, and its worker W1 launched onto it with input I1."""
    meta, f, _ = build(children=[{"id": NODE, "name": socket_name("SOCK01", "build", 1), "created": T0}])
    f["claude"].put(card(C1, title="the Conductor", busy=True))
    assert meta.step(T0)["errors"] == []
    f["claude"].put(card(W1, socket=SOCKET, parent=C1, busy=True, created=T0 + 1, last_input_uuid=I1))
    f["claude"].receipts[(W1, I1)] = {"stamp": LAUNCH}
    f["claude"].phase = lambda sid: ("done", [])
    assert meta.step(T0 + 5)["errors"] == []
    assert index.session(meta.store, W1)["assignment"] == I1
    return meta, f


def write(meta, f, note, at):
    f["records"].sockets[SOCKET] = {"name": socket_name("SOCK01", "build", 1), "id": NODE, "note": note}
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": NODE})
    assert meta.step(at)["errors"] == []
    return index.leg(meta.store, SOCKET)


def ask(meta, f, uid, stamp, at):
    f["claude"].take_input(W1, uid, stamp, busy=False, last_input_uuid=uid)
    assert meta.step(at)["errors"] == []
    return index.leg(meta.store, SOCKET)


def changes(meta):
    return [(e.facts.get("status"), e.facts.get("previous"), e.facts.get("episode"))
            for e in meta.changes().events if e.kind == "leg.changed" and e.subject == SOCKET]


def test_a_question_keeps_a_landed_leg_done_and_a_follow_up_reopens_it_until_its_own_result():
    meta, f = started()
    first = "The task.\n\n## Result\nLeg 1 landed.\n"
    leg = write(meta, f, first, T0 + 10)
    assert (leg["status"], leg["execution_id"], leg["message_uuid"], leg["attributed"]) == ("done", W1, I1, "observed")
    assert leg["note_revision"] == rules.note_revision(first)
    assert ask(meta, f, I2, QUESTION, T0 + 15)["status"] == "done"          # a question assigns nothing
    assert index.session(meta.store, W1)["assignment"] == I1
    reopened = ask(meta, f, I3, FOLLOW_UP, T0 + 20)                         # the next leg, on the same socket
    assert (reopened["status"], reopened["heading"], reopened["landed_at"]) == ("running", None, None)
    second = first + "\n## Result\nLeg 2 landed.\n"
    leg = write(meta, f, second, T0 + 25)
    assert (leg["status"], leg["message_uuid"], leg["marker"]) == ("done", I3, "5:## Result")
    assert changes(meta)[-2:] == [
        ("running", "done", None),
        ("done", "running", {"session": W1, "input": I3, "attributed": "observed",
                             "revision": rules.note_revision(second)})]


def test_a_result_that_names_an_earlier_episode_does_not_land_the_current_one():
    meta, f = started()
    ask(meta, f, I3, FOLLOW_UP, T0 + 8)
    named = "The task.\n\n## Result\nexecution_id: {}\nmessage_uuid: {}\n\nLanded.\n"
    leg = write(meta, f, named.format(W1, I1), T0 + 10)
    assert (leg["status"], leg["message_uuid"], leg["attributed"]) == ("running", I1, "named")
    leg = write(meta, f, named.format(W1.upper().replace("CC-", "cc-"), I3.upper()), T0 + 15)
    assert (leg["status"], leg["execution_id"], leg["message_uuid"]) == ("done", W1, I3)


@pytest.mark.parametrize("header,expected", [
    ("execution_id: cc-00000000-0000-4000-8000-000000000014\nmessage_uuid: " + I1,
     {"execution_id": "cc-00000000-0000-4000-8000-000000000014", "message_uuid": I1}),
    ("session: ses_dca28f222ffep1ur4BlAFJr403\ninput: msg_0123abcd", {"execution_id": "ses_dca28f222ffep1ur4BlAFJr403",
                                                                       "message_uuid": "msg_0123abcd"}),
    ("Result execution: agy-00000000-0000-4000-8000-000000000013 · first input " + I2,
     {"execution_id": "agy-00000000-0000-4000-8000-000000000013", "message_uuid": I2}),
    ("execution_id: cc-00000000-0000-4000-8000-000000000014", None),               # half an episode names none
    ("execution_id: somebody\nmessage_uuid: " + I1, None),                           # not a session id
    ("```\nexecution_id: cc-00000000-0000-4000-8000-000000000014\nmessage_uuid: " + I1 + "\n```", None),   # fenced
    ("The work landed; it was cc-00000000-0000-4000-8000-000000000014's input " + I1 + ".", None),          # prose
])
def test_the_attribution_is_the_typed_header_right_after_the_newest_landing(header, expected):
    assert rules.landing_attribution("The task.\n\n## Result\n\n" + header + "\n\nBody.\n") == expected


def test_only_the_newest_landing_is_read_and_a_continuation_names_none():
    older = "## Result\nexecution_id: cc-00000000-0000-4000-8000-000000000014\nmessage_uuid: " + I1 + "\n"
    assert rules.landing_attribution(older + "\n## PARTIAL\nNo header.\n") is None
    assert rules.landing_attribution(older + "\n## Continuation\n") is None
