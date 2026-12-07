"""P3 [ap:Y1I5DT] E1.6: ``oc.sh seat close`` records who decided. The decider comes from the calling session; its
private binding goes to the host, which then records ``{manager | session, its id, attested: true}`` itself (P2
[ap:DSXMTG] §4.11, CF-08); the CLI's own derivation serves only callers the host cannot prove; with no calling
session ``--decider`` is required."""
import pytest

import oc_meta
import oc_seat
import seat_turn

CC = "cc-11111111-2222-4333-8444-555555555555"            # the session being closed
AGY = "agy-11111111-2222-4333-8444-555555555555"
CALLER = "cc-aaaaaaaa-2222-4333-8444-555555555555"         # a Conductor or a worker closing a session itself
AGY_CALLER = "agy-aaaaaaaa-2222-4333-8444-555555555555"
MANAGER = "cc-bbbbbbbb-2222-4333-8444-555555555555"
SES = "ses_0123456789abcdefABCDEF"
SES_MANAGER = "ses_ffffffffffffffffMANAGER"
SESSION_VARS = ("CC_CONTEXT_EXECUTION_ID", "CC_CONTEXT_BINDING", "OPENCODE_SESSION_ID", "AGY_CONTEXT_EXECUTION_ID",
                "AGY_CONTEXT_BINDING")


class ProvingHost:
    """Claude and Neon hosts that advertise hold and apply P2 §4.11: a binding that verifies makes the host set the
    decider itself (attested); otherwise it records what it was told."""

    def __init__(self, bindings):
        self.bindings = bindings
        self.health = {"implemented": ["state", "close_input", "hold", "release"], "antigravity_interface": True,
                       "antigravity_operations": ["close", "hold", "release"]}
        self.calls, self.recorded = [], []

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "state":
            return {"execution_id": params["execution_id"], "generation": 2}
        closing = method == "close_input" or (method == "antigravity" and params.get("operation") == "close")
        if closing:
            told = params.get("decider") or {"kind": "unknown", "ref": None, "attested": False}
            proven = self.bindings.get(params.get("binding"))
            if proven:
                sid, cls = proven
                told = {"kind": "manager" if cls == "manager" else "session", "ref": sid, "attested": True}
            self.recorded.append(told)
        return {"closing": True}


@pytest.fixture
def host(monkeypatch):
    for name in SESSION_VARS:
        monkeypatch.delenv(name, raising=False)
    made = ProvingHost({"bind-worker": (CALLER, "job"), "bind-agy": (AGY_CALLER, "conductor"),
                        "bind-manager": (MANAGER, "manager")})
    monkeypatch.setattr(seat_turn, "_connect", lambda backend: made)

    class View:
        def __init__(self, cls):
            self.lifetime_class = cls

    class Index:                         # Meta's index, as the CLI reads a caller's stamped class
        def session(self, sid):
            return View("manager" if sid == SES_MANAGER else "job")
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: Index())
    return made


def closes(host):
    return [p for m, p in host.calls if m == "close_input" or p.get("operation") == "close"]


def test_session_decider_cf08(host, monkeypatch):
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", CALLER)
    monkeypatch.setenv("CC_CONTEXT_BINDING", "bind-worker")
    assert oc_seat.main(["close", CC]) == 0
    sent = closes(host)[-1]
    assert sent["binding"] == "bind-worker"                # the caller's binding, for the host to prove
    assert sent["decider"] == {"kind": "session", "ref": CALLER, "attested": False}   # the CLI never claims proof
    assert host.recorded[-1] == {"kind": "session", "ref": CALLER, "attested": True}
    for name in ("CC_CONTEXT_EXECUTION_ID", "CC_CONTEXT_BINDING"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("AGY_CONTEXT_EXECUTION_ID", AGY_CALLER)    # a Neon Conductor closing a session itself
    monkeypatch.setenv("AGY_CONTEXT_BINDING", "bind-agy")
    assert oc_seat.main(["close", AGY]) == 0
    assert closes(host)[-1]["binding"] == "bind-agy"
    assert host.recorded[-1] == {"kind": "session", "ref": AGY_CALLER, "attested": True}


def test_manager_decider(host, monkeypatch):
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", MANAGER)
    monkeypatch.setenv("CC_CONTEXT_BINDING", "bind-manager")
    assert oc_seat.main(["close", CC]) == 0
    assert host.recorded[-1] == {"kind": "manager", "ref": MANAGER, "attested": True}
    for name in ("CC_CONTEXT_EXECUTION_ID", "CC_CONTEXT_BINDING"):
        monkeypatch.delenv(name)
    # An OpenCode Manager: no binding the host can prove, so the CLI derives it from the stamped class, as told.
    monkeypatch.setenv("OPENCODE_SESSION_ID", SES_MANAGER)
    assert oc_seat.main(["close", CC]) == 0
    assert "binding" not in closes(host)[-1]
    assert host.recorded[-1] == {"kind": "manager", "ref": SES_MANAGER, "attested": False}


def test_no_caller_needs_decider(host, capsys):
    assert oc_seat.main(["close", CC]) != 0                 # no calling session and no --decider: refused
    assert host.calls == []
    assert "--decider" in capsys.readouterr().out
    assert oc_seat.main(["close", CC, "--decider", "dan", "--why", "[ap:ABC123]"]) == 0
    assert host.recorded[-1] == {"kind": "dan", "ref": "[ap:ABC123]", "attested": False}   # recorded as told
    assert oc_seat.main(["close", CC, "--decider", "manager", "--force"]) == 0
    assert closes(host)[-1]["force"] is True
    assert host.recorded[-1] == {"kind": "manager", "ref": None, "attested": False}


def test_opencode_close_refused_no_process(host, capsys):
    assert oc_seat.main(["close", SES, "--decider", "dan"]) != 0
    assert "no_process" in capsys.readouterr().out
    assert host.calls == []
