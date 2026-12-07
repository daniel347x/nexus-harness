"""P3 [ap:Y1I5DT] §4.1, E1.6: ``seat_turn.hold``, ``release`` and ``close`` route by the id's grammar to the owner's
verbs (P2 [ap:DSXMTG] §4.11), read the host's existing lists for ``hold`` and change nothing until it is listed."""
import pytest

import seat_turn
from engine.meta.holds import decider

CC = "cc-11111111-2222-4333-8444-555555555555"
AGY = "agy-11111111-2222-4333-8444-555555555555"
SES = "ses_0123456789abcdefABCDEF"


class Host:
    """A host double: its health lists what it offers; every call is recorded and answered plainly."""

    def __init__(self, implemented=(), operations=()):
        self.health = {"implemented": list(implemented), "antigravity_interface": True,
                       "antigravity_operations": list(operations)}
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "state":
            return {"execution_id": params["execution_id"], "generation": 4}
        return {"answered": method, **params}


@pytest.fixture
def hosts(monkeypatch):
    made = {}

    def connect(backend):
        made.setdefault(backend, Host())
        return made[backend]
    monkeypatch.setattr(seat_turn, "_connect", connect)
    return made


def test_not_advertised_changes_nothing(hosts):
    # Today's hosts: Claude lists close_input among its methods, Neon its old close, neither lists hold.
    hosts["claude"] = Host(implemented=["state", "close_input", "send"])
    hosts["antigravity"] = Host(operations=["close", "select", "changes"])
    who = decider("watch_seat", "item:7")
    for sid, backend in ((CC, "claude"), (AGY, "antigravity")):
        for answer in (seat_turn.hold(sid, "tenure", "role:inbox"),
                       seat_turn.release(sid, "role:inbox", who),
                       seat_turn.close(sid, who),
                       seat_turn.close(sid, who, force=True)):
            assert answer["ok"] is False and answer["code"] == "not_advertised", answer
            assert answer["session"] == sid
        assert hosts[backend].calls == []              # no fallback to the old close, and no read either
    # OpenCode has no process to close and no holds: refused before any host is asked.
    assert seat_turn.close(SES, who)["code"] == "no_process"
    assert seat_turn.hold(SES, "tenure", "role:inbox")["code"] == "no_holds"
    assert seat_turn.release(SES, "role:inbox", who)["code"] == "no_holds"
    assert "opencode" not in hosts


def test_advertised_hosts_get_the_owner_verbs(hosts):
    hosts["claude"] = Host(implemented=["state", "close_input", "hold", "release"])
    hosts["antigravity"] = Host(operations=["close", "hold", "release"])
    keeper = decider("keeper", "role:inbox")
    assert seat_turn.hold(CC, "base", "seatbases:b1")["ok"] is True
    assert seat_turn.release(CC, "seatbases:b1", keeper)["ok"] is True
    assert seat_turn.close(CC, keeper, force=True, binding="secret")["ok"] is True
    assert hosts["claude"].calls == [
        ("hold", {"execution_id": CC, "class": "base", "ref": "seatbases:b1", "expiry": None}),
        ("release", {"execution_id": CC, "ref": "seatbases:b1", "decider": keeper}),
        ("state", {"execution_id": CC}),
        ("close_input", {"execution_id": CC, "generation": 4, "decider": keeper, "force": True, "binding": "secret"}),
    ]
    assert seat_turn.hold(AGY, "stays", "item:9", expiry=2.0e9)["ok"] is True
    assert seat_turn.close(AGY, keeper)["ok"] is True
    assert hosts["antigravity"].calls == [
        ("antigravity", {"operation": "hold", "execution_id": AGY, "class": "stays", "ref": "item:9",
                         "expiry": 2.0e9}),
        ("antigravity", {"operation": "close", "execution_id": AGY, "force": False, "decider": keeper}),
    ]
    with pytest.raises(ValueError):
        seat_turn.hold(CC, "watch", "watches:2")       # an armed watch is never a hold
    with pytest.raises(ValueError):
        seat_turn.release(CC, "x", {"kind": "keeper", "ref": None})   # a decider is typed, never a bare dict
