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
from claude_headless import conductor_notice, quota_wake, watch_coordination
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
    assert watch_coordination.NOTICE_STAMP["kind"] == "notice"
    assert quota_wake.notice_kind({"kind": "account_switch"}) == "restart"
    assert quota_wake.notice_kind({"kind": "observer_recovery"}) == "restart"
    assert quota_wake.notice_kind({"kind": "quota_halt"}) == "quota"
    for stamp in (conductor_notice.RESTART_STAMP, watch_coordination.NOTICE_STAMP):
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
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, stamp=None: sent.append(stamp))
    monkeypatch.setattr(oc_seat, "follow_up_leg", lambda sid: 2)
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: ("cc-cond", "conductor"))
    a = SimpleNamespace(sid="ses_w", socket="[ap:LEG002]", model=None, variant=None, window=None, land_by=None,
                        force=False, check_only=False, no_wait=True, extend=False, row=None, timeout=1)
    oc_seat.cmd_resume(a)
    assert sent == [{"v": 1, "kind": "follow-up", "sender": "cc-cond", "sender_kind": "conductor", "leg": 2,
                     "socket": "[ap:LEG002]"}]


def test_a_strand_notice_is_a_restart_from_the_script():
    seen = {}
    oc = oc_strands.OpenCode.__new__(oc_strands.OpenCode)
    oc._prompt = lambda sid, text, **k: seen.update(k) or (200, {"id": k["id"]})
    assert oc.send("ses_1", "notice", "msg_1") == "delivered"
    assert seen["metadata"]["stamp"] == {"v": 1, "kind": "restart", "sender": "oc_strands", "sender_kind": "script"}
