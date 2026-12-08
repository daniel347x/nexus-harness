"""Canonical reply addresses from oc_managers.identity_of (U06-L3 + P1 [ap:NQ6Z23] §6 R6).

Socketed workers/lead seats/helpers emit `socket:[ap:S]` directly (zero `--sid`), Conductors emit `program:[ap:P]`,
and socketless program sessions emit `session:<exact-cid>` (keeping exact 32-hex `agy-`/`cc-` IDs so readers never
need prefix lookups while display labels stay short)."""
import re

import oc_agy
import oc_desk
import oc_managers
from engine.seats import batch

CID = "agy-1234abcd-5678-4ef0-8123-456789abcdef"
CC_CID = "cc-1234abcd-0000-4000-8000-000000000001"


def agy_caller(cid=CID):
    return {"conversation": cid, "backend": "antigravity", "manager": False, "numbers": []}


def claude_caller(cid=CC_CID):
    return {"conversation": cid, "backend": "claude", "manager": False, "numbers": []}


def worker_record():
    return {"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]", "labels": {"registry_n": 4}}


def test_an_agy_socketed_worker_reply_is_canonical_socket_address():
    who = oc_managers.identity_of(agy_caller(), worker_record())
    assert who["kind"] == "worker" and who["label"] == "worker on [ap:SOCK01]"
    assert who["reply"] == "socket:[ap:SOCK01]"
    assert "--sid" not in who["reply"]


def test_an_agy_session_keeps_its_short_label_and_an_exact_canonical_session_reply():
    who = oc_managers.identity_of(agy_caller(), {"role": "worker", "program": "[ap:PROG01]",
                                                 "labels": {"fork_source": "manager", "manager_session": "260"}})
    assert who["kind"] == "session" and who["fork"] and who["label"] == "session agy-1234abcd"
    assert who["reply"] == f"session:{CID}"
    sid = who["reply"].split(":", 1)[1]
    assert len(re.sub(r"[^0-9a-f]", "", sid[4:])) == 32 and oc_agy.exact_id(sid) == CID


def test_every_reader_preserves_canonical_socket_and_exact_session_without_a_host_lookup():
    sock_reply = oc_managers.identity_of(agy_caller(), worker_record())["reply"]
    assert batch.reply_target({"reply": sock_reply, "program": "[ap:PROG01]"}) == ("socket:[ap:SOCK01]", None)
    assert oc_desk.target_of({"reply": sock_reply, "program": "[ap:PROG01]"}) == {
        "target": "socket:[ap:SOCK01]", "sid": None, "socket": "[ap:SOCK01]", "fallback_program": "[ap:PROG01]",
    }

    sess_reply = oc_managers.identity_of(agy_caller(), {"role": "worker", "program": "[ap:PROG01]",
                                                        "labels": {"fork_source": "conductor"}})["reply"]
    assert sess_reply == f"session:{CID}"
    assert batch.reply_target({"reply": sess_reply, "program": "[ap:PROG01]"}) == (f"session:{CID}", CID)
    assert oc_desk.target_of({"reply": sess_reply, "program": "[ap:PROG01]"}) == {
        "target": f"session:{CID}", "sid": CID, "socket": None, "fallback_program": "[ap:PROG01]",
    }

    class NoHost:
        def __getattr__(self, name):
            raise AssertionError(f"an exact id made a host call: {name}")

        def __call__(self, *a, **k):
            raise AssertionError("an exact id made a host call")

    assert oc_agy.resolve_id(CID, NoHost()) == CID


def test_a_claude_sender_reply_is_canonical_socket_or_exact_session():
    who = oc_managers.identity_of(claude_caller(), worker_record())
    assert who["reply"] == "socket:[ap:SOCK01]"
    cfork = oc_managers.identity_of(claude_caller(), {"role": "worker", "program": "[ap:PROG01]",
                                                      "labels": {"fork_source": "conductor"}})
    assert cfork["reply"] == f"session:{CC_CID}"
