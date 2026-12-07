"""P3 [ap:Y1I5DT] E1.3: a result boundary on every runtime. ``oc_landing.result_boundary`` is the one definition
(NP4: ``oc_agy.result_boundary`` is gone), unchanged in shape and text; a Claude or an OpenCode start that names a
socket stamps it on the input it sends, exactly as Neon's starts do, with the input id chosen before the send (Claude's
recorded UUID; OpenCode's minted ``msg_`` id): the quick starts, dispatches and forks keep it with their first-input
record, and a follow-up (``resume``) stamps it on its own input at send time (the Conductor's ruling [ap:TELNDI] 1)."""
import uuid
from pathlib import Path

import pytest

import oc_agy
import oc_landing
import oc_seat
from engine.meta import rules
from test_oc_seat_first_input import (CLAUDE_AGENT, OPENCODE_AGENT, PROGRAM, SOCKET, host, record_of,  # noqa: F401
                                      wire)


def named(rec) -> dict | None:
    """What Program Core reads from a socket whose Result carries the boundary's line (rules.landing_attribution)."""
    return rules.landing_attribution("## Result\n" + rec["result_boundary"]["marker"] + "\n\nThe work.\n")


def test_claude_start_stamps_boundary(host):
    eid = oc_seat.start_quick(agent=CLAUDE_AGENT, socket=SOCKET, program=PROGRAM)
    rec = record_of(eid)
    assert rec["result_boundary"] == oc_landing.result_boundary(eid, SOCKET, rec["message_id"])
    assert rec["result_boundary"]["marker"] in rec["text"]              # the input it sends asks for the line
    assert host.sent == [rec["text"]] and list(host.receipts) == [rec["message_id"]]   # sent under the recorded uuid
    assert named(rec) == {"execution_id": eid, "message_uuid": rec["message_id"]}


def test_opencode_start_stamps_minted_msg_id(wire):
    sid = oc_seat.start_quick(agent=OPENCODE_AGENT, socket=SOCKET, program=PROGRAM)
    rec = record_of(sid)
    assert rec["message_id"].startswith("msg_")                         # oc_client.new_message_id, before the send
    assert rec["result_boundary"] == oc_landing.result_boundary(sid, SOCKET, rec["message_id"])
    assert rec["result_boundary"]["marker"] in rec["text"]
    prompts = [body for method, route, body in wire.calls if route == f"/api/session/{sid}/prompt"]
    assert prompts == [{"text": rec["text"], "metadata": {"stamp": rec["stamp"]}, "id": rec["message_id"]}]
    assert named(rec) == {"execution_id": sid, "message_uuid": rec["message_id"]}


def test_neon_unchanged():
    eid, mid = "agy-11111111-2222-4333-8444-555555555555", "66666666-7777-4888-9999-000000000000"
    assert oc_landing.result_boundary(eid, "[ap:SOCK01]", mid) == {
        "execution_id": eid, "socket": "[ap:SOCK01]", "message_uuid": mid,
        "marker": f"Result execution: {eid} · first input {mid}"}          # the shape and the text, unchanged
    assert not hasattr(oc_agy, "result_boundary")                      # NP4: one definition
    source = (Path(oc_agy.__file__).read_text(encoding="utf-8"))
    assert "def result_boundary" not in source
    assert rules.landing_attribution("## Result\n" + oc_landing.result_boundary(eid, "[ap:SOCK01]", mid)["marker"]
                                     + "\n") == {"execution_id": eid, "message_uuid": mid}


# ---------------------------------------------------------------------- E1.3's six other starts (Leg 2)
# Dispatches and forks keep the boundary with their first input; a follow-up stamps it on its own input at send time,
# as Neon's resume does (the Conductor's ruling [ap:TELNDI] 1): its id chosen before the send, no first-input record.

def stamped(rec, sid) -> None:
    """A first-input record whose input asks for the boundary of its own session and its own pinned input id."""
    assert (rec["session"], rec["socket"]) == (sid, SOCKET)
    assert rec["result_boundary"] == oc_landing.result_boundary(sid, SOCKET, rec["message_id"])
    assert rec["text"].endswith("\n\n" + oc_agy.result_instructions(rec["result_boundary"]))
    assert named(rec) == {"execution_id": sid, "message_uuid": rec["message_id"]}


def prompts_of(wire, sid) -> list:
    return [body for method, route, body in wire.calls if route == f"/api/session/{sid}/prompt"]


def test_opencode_dispatch_stamps_minted_msg_id(wire, monkeypatch):
    monkeypatch.setattr(oc_seat, "validate_cast_runtime", lambda *a, **k: None)
    sid = oc_seat.start_dispatch(agent="sol61-xhigh", socket=SOCKET, program=PROGRAM)
    rec = record_of(sid)
    assert rec["backend"] == "opencode" and rec["message_id"].startswith("msg_")
    stamped(rec, sid)
    assert rec["text"].startswith(oc_seat.dispatch_prompt(sid=sid, socket=SOCKET, program=PROGRAM, lead=False))
    assert prompts_of(wire, sid) == [{"text": rec["text"], "metadata": {"stamp": rec["stamp"]}, "id": rec["message_id"]}]


def test_opencode_quick_fork_stamps_minted_msg_id(wire, monkeypatch):
    model = {"providerID": "deepseek", "id": "deepseek-v4-flash"}
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda s: s)
    monkeypatch.setattr(oc_seat, "session_of", lambda s: {"id": s, "agent": OPENCODE_AGENT, "model": model,
                                                          "metadata": {}})
    monkeypatch.setattr(oc_seat, "oc_messages", lambda s: [{"id": "msg_before"}])

    def fork(source, title, metadata=None, before=None, **kw):
        wire.sessions["ses_fork1"], wire.history["ses_fork1"] = {"id": "ses_fork1", "metadata": metadata}, []
        return "ses_fork1"
    monkeypatch.setattr(oc_seat, "fork_session", fork)
    sid = oc_seat.start_quick_fork(source="ses_manager", before="msg_before", socket=SOCKET, program=PROGRAM)
    rec = record_of(sid)
    assert rec["backend"] == "opencode" and rec["message_id"].startswith("msg_")
    stamped(rec, sid)
    assert rec["text"].startswith(oc_seat.fork_prompt(sid=sid, socket=SOCKET, program=PROGRAM, map_handles=[]))
    assert prompts_of(wire, sid) == [{"text": rec["text"], "metadata": {"stamp": rec["stamp"]}, "id": rec["message_id"]}]


def test_claude_dispatch_stamps_boundary(host):
    eid = oc_seat.start_dispatch_claude(agent="opus55", socket=SOCKET, program=PROGRAM)
    rec = record_of(eid)
    assert rec["backend"] == "claude"
    stamped(rec, eid)
    assert rec["text"].startswith(oc_seat.dispatch_prompt(sid=eid, socket=SOCKET, program=PROGRAM, lead=False))
    assert host.sent == [rec["text"]] and list(host.receipts) == [rec["message_id"]]   # sent under the recorded uuid


def test_claude_fork_stamps_boundary(host, tmp_path, monkeypatch):
    from test_oc_seat_fork import SOCKET_BODY, a_base, cli

    class Notes:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read_note(self, socket):
            return f"[name: not editable] {socket}", SOCKET_BODY
    monkeypatch.setattr(oc_seat, "Workflowy", Notes)
    host.health["seat_fork"] = 1
    base = a_base(host, tmp_path)
    code, _ = cli(monkeypatch, "fork", "--base", base, "--socket", SOCKET, "--no-wait")
    assert code == 0
    eid = next(e for e in host.records if e != base)
    rec = record_of(eid)
    assert rec["backend"] == "claude"
    stamped(rec, eid)
    assert rec["text"].startswith(oc_seat.fork_claude_prompt(sid=eid, base=base, base_socket="[ap:BASE]",
                                                             socket=SOCKET, program="[ap:ROOT]"))
    assert host.sent[-1] == rec["text"] and rec["message_id"] in host.receipts


def follow_up_fixture(monkeypatch, backend, labels=None):
    """A follow-up to an idle seat on either backend, offline: what is sent, under which input id."""
    from types import SimpleNamespace

    import oc_claude
    seen = {"sent": []}
    sid = "ses_worker" if backend == "opencode" else "cc-11111111-2222-4333-8444-555555555555"
    for name, value in {"stamp_sender": lambda: ("cc-conductor", "conductor"), "follow_up_leg": lambda s: 2,
                        "seal_warning": lambda p: None, "resolve_sid": lambda s: s, "oc_status": lambda: (True, {}),
                        "oc_messages": lambda s: [], "seat_context": lambda *a, **k: (1, 100, .65),
                        "split_session_turns": lambda *a: ([], []),
                        "oc_request": lambda *a: (200, {"agent": "a", "metadata": labels or {},
                                                        "model": {"providerID": "p", "id": "m"}}),
                        "send": lambda s, text, **kw: seen["sent"].append((text, kw.get("id"))),
                        "claude_parent": lambda s: (s, {"labels": labels or {}})}.items():
        monkeypatch.setattr(oc_seat, name, value)
    monkeypatch.setattr(oc_claude, "switch_choice", lambda *a: {"model": None, "effort": None})
    monkeypatch.setattr(oc_claude, "follow_up",
                        lambda s, text, **kw: seen["sent"].append((text, kw.get("message_uuid"))))
    args = SimpleNamespace(sid=sid, socket=SOCKET, row=None, timeout=1, force=False, check_only=False, extend=False,
                           no_wait=True, window=None, land_by=None, model=None, variant=None)
    return sid, args, seen


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_follow_up_stamps_boundary_on_its_own_input(monkeypatch, backend):
    sid, args, seen = follow_up_fixture(monkeypatch, backend)
    oc_seat.cmd_resume(args)
    ((text, input_id),) = seen["sent"]
    assert input_id.startswith("msg_") if backend == "opencode" else str(uuid.UUID(input_id)) == input_id
    boundary = oc_landing.result_boundary(sid, SOCKET, input_id)           # its own input, chosen before the send
    assert text == oc_seat.follow_up_prompt(sid, SOCKET) + "\n\n" + oc_agy.result_instructions(boundary)
    assert rules.landing_attribution("## Result\n" + boundary["marker"] + "\n") == {"execution_id": sid,
                                                                                     "message_uuid": input_id}
    assert not oc_seat.first_input_path(sid).exists()                       # a follow-up is not a first input


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_follow_up_without_a_result_or_with_its_own_text_is_unchanged(monkeypatch, backend):
    sid, args, seen = follow_up_fixture(monkeypatch, backend, labels={"result_required": "false"})
    oc_seat.cmd_resume(args)                                                # a seat that owes no Result
    assert seen["sent"][-1][0] == oc_seat.follow_up_prompt(sid, SOCKET)
    sid, args, seen = follow_up_fixture(monkeypatch, backend)
    args.message, args.sender = "BACK from the relay\nL2: fix the addendum", ("oc_relay", "script")
    oc_seat.cmd_resume(args)                                                # a caller's own text, as Neon's resume
    assert seen["sent"][-1][0] == args.message and seen["sent"][-1][1]      # still under its chosen id
