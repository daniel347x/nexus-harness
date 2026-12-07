"""The reply line of a Neon (agy-) sender carries its exact id (P1 [ap:NQ6Z23] §6 R6, third bullet).

A short `agy-` plus 8 hex in a reply line made every answer to a Neon sender resolve a prefix, and that lookup held
the Claude host's loop for tens of seconds on 12-06/07 (P1 §3.3). The exact id needs no lookup: every reader of the
line takes it as it is, and `oc_agy.resolve_id` answers it with no host call. Labels may stay short."""
import re

import oc_agy
import oc_desk
import oc_managers
from engine.seats import batch

CID = "agy-1234abcd-5678-4ef0-8123-456789abcdef"


def agy_caller(cid=CID):
    return {"conversation": cid, "backend": "antigravity", "manager": False, "numbers": []}


def claude_caller(cid="cc-1234abcd-0000-4000-8000-000000000001"):
    return {"conversation": cid, "backend": "claude", "manager": False, "numbers": []}


def worker_record():
    return {"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]", "labels": {"registry_n": 4}}


def sid_of(reply):
    m = re.fullmatch(r'oc\.sh steer "\[ap:[A-Z0-9]+\]" --sid (\S+)', reply)
    assert m, reply
    return m.group(1)


def test_an_agy_sender_reply_carries_the_exact_id():
    who = oc_managers.identity_of(agy_caller(), worker_record())
    assert who["kind"] == "worker" and who["label"] == "worker on [ap:SOCK01]"
    sid = sid_of(who["reply"])
    assert sid == CID
    assert len(re.sub(r"[^0-9a-f]", "", sid[4:])) == 32 and oc_agy.exact_id(sid) == CID


def test_an_agy_session_keeps_its_short_label_and_an_exact_reply():
    who = oc_managers.identity_of(agy_caller(), {"role": "worker", "program": "[ap:PROG01]",
                                                 "labels": {"fork_source": "manager", "manager_session": "260"}})
    assert who["kind"] == "session" and who["fork"] and who["label"] == "session agy-1234abcd"
    assert who["reply"] == f'oc.sh steer "[ap:PROG01]" --sid {CID}'


def test_every_reader_of_the_line_takes_the_exact_id_without_a_host_lookup():
    reply = oc_managers.identity_of(agy_caller(), worker_record())["reply"]
    assert batch.reply_target({"reply": reply}) == ("[ap:PROG01]", CID)
    assert oc_desk.target_of({"reply": reply}) == {"target": "[ap:PROG01]", "sid": CID, "socket": None}

    class NoHost:
        def __getattr__(self, name):
            raise AssertionError(f"an exact id made a host call: {name}")

        def __call__(self, *a, **k):
            raise AssertionError("an exact id made a host call")

    assert oc_agy.resolve_id(CID, NoHost()) == CID


def test_a_claude_sender_reply_is_unchanged():
    who = oc_managers.identity_of(claude_caller(), worker_record())
    assert who["reply"] == 'oc.sh steer "[ap:PROG01]" --sid cc-1234abcd'
