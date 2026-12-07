"""The send stamp (contract [ap:CLOD2S] §1c, §2.2, §2.3), offline: every script sender and the host's own senders put
a kind on the message they send, never read from its wording. Claude sends it only to a host whose health advertises
`send_stamp` (an older host would refuse the unknown parameter); OpenCode carries it in the prompt's metadata."""
import sys
from types import SimpleNamespace

import pytest

import oc_claude
import oc_client
import oc_pack
import oc_seat
import oc_stamp
import oc_steer
import oc_strands
from claude_headless import conductor_notice, quota_wake
from claude_headless.host import validate_stamp

STAMP = {"v": 1, "kind": "steer", "sender": "cc-x", "sender_kind": "manager"}


class Host:
    """A host answering send/steer/receipt; `send_stamp` in its health or not."""

    def __init__(self, stamps: bool):
        self.health = {"implemented": ["send", "steer", "receipt"], **({"send_stamp": 1} if stamps else {})}
        self.calls = []

    def call(self, method, *, wait=None, **p):
        self.calls.append((method, p))
        if method in ("send", "steer"):
            return {"message_uuid": p["mid"], "acknowledged": True, "delivered": True, "status": "acknowledged"}
        return None


@pytest.mark.parametrize("stamps", [True, False])
def test_claude_sends_carry_the_stamp_only_to_a_host_that_takes_it(stamps):
    host = Host(stamps)
    oc_claude.deliver(host, "cc-1", 1, "hello", stamp=STAMP)
    oc_claude.steer(host, "cc-1", 1, "steer", stamp=STAMP, out=lambda *a: None)
    for method, params in host.calls:
        assert ("stamp" in params) is stamps                  # an old host gets exactly today's call
        if stamps:
            assert params["stamp"] == STAMP
    assert oc_claude.stamp_params(host, None) == {}
    assert oc_claude.stamp_params(None, STAMP) == {}


def test_the_host_validates_a_stamp_by_shape_and_never_refuses():
    assert validate_stamp(None) is None
    assert validate_stamp(STAMP) == STAMP
    assert validate_stamp({"v": 1, "leg": 2, "row": None, "x": 1.5}) == {"v": 1, "leg": 2, "row": None, "x": 1.5}
    assert "invalid" in validate_stamp("steer")
    assert "invalid" in validate_stamp({f"k{i}": 1 for i in range(9)})
    assert "invalid" in validate_stamp({"Kind": "steer"})
    assert "invalid" in validate_stamp({"kind": ["steer"]})
    assert "invalid" in validate_stamp({"kind": "x" * 2001})
    assert "invalid" in validate_stamp({"v": float("nan")})
    assert oc_stamp.read_send_stamp({"stamp": validate_stamp("bad")})["warnings"]


def test_host_senders_stamp_their_own_kind():
    assert conductor_notice.RESTART_STAMP["kind"] == "restart"
    assert quota_wake.notice_kind({"kind": "account_switch"}) == "restart"
    assert quota_wake.notice_kind({"kind": "observer_recovery"}) == "restart"
    assert quota_wake.notice_kind({"kind": "quota_halt"}) == "quota"
    stamp = conductor_notice.RESTART_STAMP
    assert oc_stamp.read_send_stamp(stamp)["warnings"] == [] and validate_stamp(stamp) == stamp


def test_oc_prompt_and_oc_pack_send_carry_metadata_only_with_a_stamp(monkeypatch):
    bodies = []
    monkeypatch.setattr(oc_client, "oc_request", lambda method, path, body=None, **k: bodies.append(body)
                        or (200, {"id": "msg_1"}))
    oc_client.oc_prompt("ses_1", "hi")
    oc_client.oc_prompt("ses_1", "hi", delivery="steer", metadata={"stamp": STAMP})
    assert bodies == [{"text": "hi"}, {"text": "hi", "delivery": "steer", "metadata": {"stamp": STAMP}}]
    sent = []
    monkeypatch.setattr(oc_pack, "oc_prompt", lambda sid, text, **k: sent.append(k) or (200, {"id": "msg_2"}))
    assert oc_pack.send("ses_1", "hi") == "msg_2"
    oc_pack.send("ses_1", "hi", stamp=STAMP)
    assert sent == [{}, {"metadata": {"stamp": STAMP}}]


@pytest.mark.parametrize("message,kind", [
    ("Dan rules: stop. (relayed by Manager-Session-285)", "relay"),
    ("Manager-Session-285 writes: hello (from Manager-Session-285, not Dan)", "steer"),
    ("Conductor -001 of [ap:JZL9NG] rules: go (from Conductor -001 of [ap:JZL9NG], not Dan)", "relay"),
    ("worker on [ap:KNFM0Y] asks: which? (from worker on [ap:KNFM0Y], not Dan)", "question"),
    ("no label at all", None),
])
def test_a_steer_takes_its_kind_from_the_label_it_composed(message, kind, capsys):
    who = {"conversation": "cc-abc", "kind": "conductor"}
    stamp = oc_steer.steer_stamp(message, who)
    assert (stamp["kind"], stamp["sender"], stamp["sender_kind"]) == (kind, "cc-abc", "conductor")
    assert "⚠️" not in capsys.readouterr().out


def test_sender_of_a_caller_identity():
    assert oc_stamp.sender_of({"conversation": "cc-1", "kind": "session", "fork": True}) == ("cc-1", "fork")
    assert oc_stamp.sender_of({"conversation": None, "kind": "unknown"}) == ("terminal", "unknown")
    assert oc_stamp.sender_of({"conversation": "ses_m", "manager": True}) == ("ses_m", "manager")
    assert oc_stamp.sender_of(None) == ("terminal", "unknown")


@pytest.mark.parametrize("caller", [None, {"kind": "unknown"}, {"conversation": "cc-c", "kind": "conductor"},
                                     {"conversation": "ses_m", "kind": "manager"}])
def test_allocator_stamp_never_uses_the_calling_session(caller, monkeypatch, capsys):
    monkeypatch.setattr(oc_steer, "identify", lambda: pytest.fail("allocator needs no session lookup"))
    message = "Seat allocator writes: carry on (from Seat allocator, not Dan)"
    stamp = oc_steer.steer_stamp(message, caller)
    assert stamp == {"v": 1, "kind": "steer", "sender": "allocator", "sender_kind": "allocator"}
    assert oc_stamp.read_send_stamp(stamp)["warnings"] == []
    assert capsys.readouterr().out == ""


def test_a_follow_up_is_stamped_with_its_leg_socket_and_row(monkeypatch, capsys):
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: ("cc-cond", "conductor"))
    monkeypatch.setattr(oc_seat, "follow_up_leg", lambda sid: 3)
    stamp = oc_seat.follow_up_stamp("ses_w", "[ap:knfm0y]", "ANALYST.test_runner")
    assert stamp == {"v": 1, "kind": "follow-up", "sender": "cc-cond", "sender_kind": "conductor", "leg": 3,
                     "socket": "[ap:KNFM0Y]", "row": "ANALYST.test_runner"}
    assert capsys.readouterr().out == ""                           # a normal follow-up prints nothing new
    monkeypatch.setattr(oc_seat, "follow_up_leg", lambda sid: None)
    stamp = oc_seat.follow_up_stamp("ses_w", "[ap:KNFM0Y]")
    assert "leg" not in stamp and stamp["kind"] == "follow-up"     # sent anyway, with one ⚠️ line
    assert capsys.readouterr().out.count("⚠️") == 1


def test_a_launch_or_follow_up_names_its_line_within_the_hosts_eight_keys(monkeypatch, capsys):
    """M2 (spec [ap:VXED27] §25, Meta's choice 2): a follow-up's send stamp names the line it serves (--line, cleaned
    by engine.meta.vocab; else its socket's title read now; unread: none, sent anyway). With it the stamp holds eight
    keys, which the host takes whole (its cap), and oc_stamp reads the line back."""
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: ("cc-cond", "conductor"))
    monkeypatch.setattr(oc_seat, "follow_up_leg", lambda sid: 2)
    stamp = oc_seat.follow_up_stamp("ses_w", "[ap:LEG002]", "IMPL.primary", line="  M2   the write side ")
    assert stamp == {"v": 1, "kind": "follow-up", "sender": "cc-cond", "sender_kind": "conductor", "leg": 2,
                     "socket": "[ap:LEG002]", "row": "IMPL.primary", "line": "M2 the write side"}
    assert len(oc_stamp.SEND_KEYS) == 8 and validate_stamp(stamp) == stamp
    assert oc_stamp.read_send_stamp({"stamp": stamp})["line"] == "M2 the write side"
    asked = []
    monkeypatch.setattr(oc_seat, "quiet_socket_read", lambda s: asked.append(s) or (
        "⚖️ DISPATCHED · RESULT · One engine · M3 the shape · Leg 2 · contract [ap:VXED27]",
        "```yaml\ndispatch:\n  line: M3 the shape\n```\n", ""))
    assert oc_seat.follow_up_stamp("ses_w", "[ap:LEG003]")["line"] == "M3 the shape" and asked == ["[ap:LEG003]"]
    monkeypatch.setattr(oc_seat, "quiet_socket_read", lambda s: None)
    assert "line" not in oc_seat.follow_up_stamp("ses_w", "[ap:LEG004]")
    assert capsys.readouterr().out == ""                           # a normal follow-up prints nothing new


@pytest.mark.parametrize("verb", [["quick", "--agent", "quick-x", "--socket", "[ap:S]"],
                                  ["dispatch", "--agent", "a", "--socket", "[ap:S]", "--program", "[ap:P]"],
                                  ["fork", "--base", "sb-x", "--socket", "[ap:S]"], ["resume", "ses_w", "--socket", "[ap:S]"]])
def test_every_socket_bound_start_takes_line(verb):
    assert oc_seat.parser().parse_args([*verb, "--line", "M2 the write side"]).line == "M2 the write side"
    assert oc_seat.parser().parse_args(verb).line is None          # default: its socket's title at that moment


def test_follow_up_leg_counts_the_legs_oc_telemetry_draws(monkeypatch):
    import oc_telemetry
    steps = [{"k": "user", "text": "You are a QUICK WORKER …"}, {"k": "assistant"},
             {"k": "user", "text": "FOLLOW-UP from your conductor (session x)"}, {"k": "assistant"},
             {"k": "user", "text": "Dan rules: also this"}]
    inv = SimpleNamespace(con=None, get=lambda sid: {"sid": sid} if sid == "ses_w" else None)
    monkeypatch.setattr(oc_telemetry, "Inventory", lambda: inv)
    monkeypatch.setattr(oc_telemetry, "load_steps", lambda inv, s, use_cache=True: (steps, "read"))
    assert oc_seat.follow_up_leg("ses_w") == 3                     # two legs so far: this follow-up is the third
    assert oc_seat.follow_up_leg("ses_gone") is None
    monkeypatch.setattr(oc_telemetry, "load_steps", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert oc_seat.follow_up_leg("ses_w") is None


def test_resume_sends_the_follow_up_stamp_on_opencode(monkeypatch):
    sent = []
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda s: s)
    monkeypatch.setattr(oc_seat, "oc_request", lambda m, p: (200, {"id": "ses_w", "agent": "a", "metadata": {},
                                                                   "model": {"providerID": "p", "id": "m"}}))
    monkeypatch.setattr(oc_seat, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [])
    monkeypatch.setattr(oc_seat, "seat_context", lambda *a, **k: (1, 100, 0.65))
    monkeypatch.setattr(oc_seat, "split_session_turns", lambda s, m: ([], []))
    monkeypatch.setattr(oc_seat, "seal_warning", lambda p: None)
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, stamp=None, **k: sent.append(stamp))
    monkeypatch.setattr(oc_seat, "follow_up_leg", lambda sid: 2)
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: ("cc-cond", "conductor"))
    a = SimpleNamespace(sid="ses_w", socket="[ap:LEG002]", model=None, variant=None, window=None, land_by=None,
                        force=False, check_only=False, no_wait=True, extend=False, row=None, timeout=1)
    oc_seat.cmd_resume(a)
    assert sent == [{"v": 1, "kind": "follow-up", "sender": "cc-cond", "sender_kind": "conductor", "leg": 2,
                     "socket": "[ap:LEG002]"}]
    a.line = "M2 the write side"                                   # resume --line: the line on its send stamp
    oc_seat.cmd_resume(a)
    assert sent[-1]["line"] == "M2 the write side" and sent[-1]["socket"] == "[ap:LEG002]"


def test_a_strand_notice_is_a_restart_from_the_script():
    seen = {}
    oc = oc_strands.OpenCode.__new__(oc_strands.OpenCode)
    oc._prompt = lambda sid, text, **k: seen.update(k) or (200, {"id": k["id"]})
    assert oc.send("ses_1", "notice", "msg_1") == "delivered"
    assert seen["metadata"]["stamp"] == {"v": 1, "kind": "restart", "sender": "oc_strands", "sender_kind": "script"}


# Relay series additions: existing test bodies above remain unchanged.
def relay_resume_fixture(monkeypatch, backend):
    seen = {"sent": [], "waits": [], "metadata": {}, "busy": False, "context": False}
    sid = "ses_worker" if backend == "opencode" else "cc-worker"
    args = SimpleNamespace(sid=sid, socket="[ap:SOCKET]", row="IMPL.primary", timeout=540, force=False,
                           check_only=False, extend=False, no_wait=False, window=None, land_by=None,
                           model=None, variant=None)
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: ("cc-conductor", "conductor"))
    monkeypatch.setattr(oc_seat, "follow_up_leg", lambda sid: 4)
    monkeypatch.setattr(oc_seat, "seal_warning", lambda p: None)
    monkeypatch.setattr(oc_seat, "rang", lambda sid, code: code)
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda sid: sid)
    monkeypatch.setattr(oc_seat, "oc_request", lambda *a: (200, {"agent": "a", "metadata": seen["metadata"],
                         "model": {"providerID": "p", "id": "m"}}))
    monkeypatch.setattr(oc_seat, "oc_status", lambda: (True, {sid: {}} if seen["busy"] else {}))
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [])
    monkeypatch.setattr(oc_seat, "seat_context", lambda *a, **k: (80 if seen["context"] else 1, 100, .65))
    monkeypatch.setattr(oc_seat, "split_session_turns", lambda *a: ([{}, {}], []))
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, **kw: seen["sent"].append((text, kw["stamp"]))
                        or seen.setdefault("ids", []).append(kw.get("id")))
    monkeypatch.setattr(oc_seat, "do_wait",
                        lambda sid, maximum, **kw: seen["waits"].append((sid, maximum, kw)) or 2)
    monkeypatch.setattr(oc_seat, "claude_parent", lambda sid: (sid, {"labels": seen["metadata"]}))
    monkeypatch.setattr(oc_claude, "switch_choice", lambda *a: {"model": None, "effort": None})
    def follow_up(sid, text, **kw):
        from oc_backend import SeatError
        if seen["busy"]:
            raise SeatError("Busy refusal")
        if seen["context"]:
            raise SeatError("Context target reached", exit_code=3)
        assert kw["force"] is False
        seen["sent"].append((text, kw["stamp"]))
        seen.setdefault("ids", []).append(kw.get("message_uuid"))
    monkeypatch.setattr(oc_claude, "follow_up", follow_up)
    monkeypatch.setattr(oc_claude, "wait",
                        lambda sid, **kw: seen["waits"].append((sid, kw["max_s"], {})) or 2)
    return args, seen


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_relay_resume_inputs_preserve_absent_bytes_and_override_both_fields(monkeypatch, backend):
    args, seen = relay_resume_fixture(monkeypatch, backend)
    for custom in (False, True):
        if custom:
            args.message, args.sender = "BACK from the relay\nL2: fix the addendum", ("oc_relay", "script")
        assert oc_seat.cmd_resume(args) == 2
        text, stamp = seen["sent"][-1]
        # the standard follow-up asks for its own input's result boundary (P3 [ap:Y1I5DT] E1.3); a relay's text is its own
        assert text == (args.message if custom else oc_seat.follow_up_text(args.sid, args.socket, seen["ids"][-1], None,
                                                                            {}) if backend == "opencode"
                        else oc_seat.follow_up_prompt(args.sid, args.socket))
        assert seen["ids"][-1] or backend == "claude"                    # its input id, chosen before the send
        assert stamp == {"v": 1, "kind": "follow-up", "sender": "oc_relay" if custom else "cc-conductor",
                         "sender_kind": "script" if custom else "conductor", "leg": 4,
                         "socket": "[ap:SOCKET]", "row": "IMPL.primary"}
    assert len(seen["waits"]) == 2
    if backend == "opencode":
        assert all(wait[2] == {"after": 2} for wait in seen["waits"])


@pytest.mark.parametrize("backend", ["opencode", "claude"])
@pytest.mark.parametrize("guard", ["busy", "pre_pass", "context"])
def test_relay_resume_inputs_keep_every_existing_refusal(monkeypatch, backend, guard):
    from oc_backend import SeatError
    args, seen = relay_resume_fixture(monkeypatch, backend)
    args.message, args.sender = "BACK from the relay\nC7: rerun the test", ("oc_relay", "script")
    if guard == "pre_pass":
        seen["metadata"]["pre_pass"] = True
    else:
        seen[guard] = True
    if backend == "opencode" and guard == "context":
        assert oc_seat.cmd_resume(args) == 3
    else:
        with pytest.raises((SystemExit, SeatError)):
            oc_seat.cmd_resume(args)
    assert seen["sent"] == [] and seen["waits"] == []
    # The explicit sender API is part of this test's contract as well as the guard.
    assert oc_seat.follow_up_stamp(args.sid, args.socket, args.row, sender=args.sender)["sender_kind"] == "script"


def test_relay_send_stamp_override_does_not_change_defaults_or_seed_identity(monkeypatch):
    calls = []
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: calls.append("caller") or ("ses_owner", "conductor"))
    normal = oc_seat.send_stamp_for("follow-up", leg=2, socket="[ap:SOCKET]", row="IMPL.primary")
    scripted = oc_seat.send_stamp_for("follow-up", leg=2, socket="[ap:SOCKET]", row="IMPL.primary",
                                     sender=("oc_relay", "script"))
    assert calls == ["caller"]
    assert scripted == {**normal, "sender": "oc_relay", "sender_kind": "script"}


@pytest.mark.parametrize("backend", ["opencode", "claude"])
def test_relay_resume_scope_is_exported_before_send_without_an_extra_input(monkeypatch, backend):
    args, seen = relay_resume_fixture(monkeypatch, backend)
    sent = seen["sent"]
    class ObservedArgs(SimpleNamespace):
        def __setattr__(self, key, value):
            if key == "resume_scope":
                assert sent == []
                seen["scope_before_send"] = value
            super().__setattr__(key, value)
    observed = ObservedArgs(**vars(args))
    observed.message, observed.sender = "BACK from the relay\nC7: check the test", ("oc_relay", "script")
    assert oc_seat.cmd_resume(observed) == 2
    expected = {"backend": "opencode", "after": 2} if backend == "opencode" else {
        "backend": "claude", "sid": "cc-worker", "prior_input_uuid": None}
    assert observed.resume_scope == seen["scope_before_send"] == expected
