"""Item 108, the callers (fix ζ leg 2, DECISION [ap:9SZODR]): what the CLI says once a Send's receipt is ``withheld``
(never written: nothing reached the agent) or ``uncertain`` (it may not have reached it). Adoption leaves such inputs
pending, never resent, so the CLI reads their receipts and says so:
- ``deliver`` and ``steer`` stop watching at once with exit 4 (attention) and the next step, and never resend;
- ``wait``/``status``/``info`` (``oc_seat.sh wait``) report attention, naming the release command, instead of
  "running" forever while the process is not working;
- the steer gate names the stuck input and the release command, and still steers the new message (no new refusal);
- the newest input's ``withheld`` is worded as never delivered, not "effects uncertain".
A running turn and an ordinary pending input read exactly as before, with no extra host read while a turn runs.
Offline: test_oc_claude's scripted FakeHost and test_oc_steer_claude's program fixture."""
import uuid

import pytest

import oc_backend
import oc_claude
import oc_steer
from oc_backend import SeatError
from test_oc_claude import Clock, FakeHost, eid_of, live, nosleep
from test_oc_launch_claude import env  # noqa: F401  (the shared fixture steer_env builds on)
from test_oc_steer_claude import MESSAGE, conductor, steer, steer_env  # noqa: F401  (steer_env is a fixture)

RELEASE = "--release-input"


def stuck_receipt(mid, status, **extra):
    """A receipt as adoption leaves an unwritten input: still pending on the host, never acknowledged."""
    return {"message_uuid": mid, "submitted": "the message", "status": status, "durable": True, "written": False,
            "acknowledged": False, "completed": False, "results": [],
            **({"withheld": True} if status == "withheld" else {}), **extra}


def becomes(host, status):
    """The host turns every receipt it answers into ``status`` (a host killed and restarted during the watch)."""
    real = host.m_receipt

    def receipt(execution_id, message_uuid):
        host.receipts[message_uuid].update(stuck_receipt(message_uuid, status, submitted=host.receipts[message_uuid]
                                                         .get("submitted"), kind=host.receipts[message_uuid].get("kind")))
        return real(execution_id, message_uuid)
    host.m_receipt = receipt


def receipt_reads(host):
    return [p for method, p in host.calls if method == "receipt"]


# ------------------------------------------------------------------------------------ 1 · deliver and steer

def test_deliver_stops_at_once_on_a_withheld_receipt_with_the_next_step_and_never_resends(tmp_path):
    host = FakeHost(tmp_path, live())
    host.auto_ack = False
    becomes(host, "withheld")
    with pytest.raises(SeatError) as raised:
        oc_claude.deliver(host, eid_of(), 1, "the message", out=lambda line: None, sleep=nosleep, clock=Clock())
    text = str(raised.value)
    assert raised.value.exit_code == oc_backend.EXIT_ATTENTION
    assert "never delivered" in text and "nothing reached" in text and RELEASE in text and "new message UUID" in text
    assert host.sent == ["the message"] and len(receipt_reads(host)) == 1          # one Send, one read: stopped at once


def test_deliver_keeps_its_uncertain_stop(tmp_path):
    host = FakeHost(tmp_path, live())
    host.auto_ack = False
    becomes(host, "uncertain")
    with pytest.raises(SeatError) as raised:
        oc_claude.deliver(host, eid_of(), 1, "the message", out=lambda line: None, sleep=nosleep, clock=Clock())
    assert raised.value.exit_code == oc_backend.EXIT_ATTENTION and "became uncertain" in str(raised.value)
    assert host.sent == ["the message"]


def test_steer_stops_at_once_on_a_withheld_receipt_and_never_resends(tmp_path):
    host = FakeHost(tmp_path, live(native_session_state="running", primary_turn_open=True))
    host.deliver_steers = False
    becomes(host, "withheld")
    with pytest.raises(SeatError) as raised:
        oc_claude.steer(host, eid_of(), 1, "the steer", out=lambda line: None, sleep=nosleep, clock=Clock())
    text = str(raised.value)
    assert raised.value.exit_code == oc_backend.EXIT_ATTENTION
    assert "never delivered" in text and "nothing reached" in text and "new message UUID" in text
    assert host.steered == ["the steer"] and host.sent == []


# ------------------------------------------------------------------------------------ 3 · seat wait and the gate

@pytest.mark.parametrize("status,words", [("withheld", "was never delivered"), ("uncertain", "may not have reached")])
def test_wait_and_info_report_attention_for_a_stuck_pending_input_naming_the_release(tmp_path, status, words):
    mid = str(uuid.uuid4())
    host = FakeHost(tmp_path, live(last_input_uuid=mid, pending_message_uuids=[mid]))
    host.auto_ack = False
    host.receipts[mid] = stuck_receipt(mid, status)
    eid, lines = eid_of(), []
    assert oc_claude.wait(eid, host=host, out=lines.append, max_s=5, sleep=nosleep, clock=Clock()) == \
        oc_backend.EXIT_ATTENTION
    text = "\n".join(lines)
    assert "NEEDS ATTENTION" in text and words in text and mid in text
    assert f"resolve {eid} {RELEASE}" in text
    if status == "withheld":
        assert "effects uncertain" not in text and "send it again" in text
    shown = []
    assert oc_claude.info(eid, host=host, out=shown.append)["phase"] == "attention"
    assert any(words in line for line in shown)


def test_a_running_turn_and_an_ordinary_pending_input_read_as_before(tmp_path):
    mid = str(uuid.uuid4())
    turning = FakeHost(tmp_path, live(last_input_uuid=mid, pending_message_uuids=[mid], native_session_state="running"))
    turning.receipts[mid] = stuck_receipt(mid, "uncertain")      # even an uncertain one, while its turn runs
    lines = []
    assert oc_claude.wait(eid_of(), host=turning, out=lines.append, max_s=5, sleep=nosleep, clock=Clock()) == \
        oc_backend.EXIT_RUNNING
    assert not receipt_reads(turning)                            # a running turn costs no extra read
    assert lines[0].startswith("⚙️") and "accepted input awaiting its result" in lines[0]
    waiting = FakeHost(tmp_path, live(last_input_uuid=mid, pending_message_uuids=[mid]))
    waiting.auto_ack = False
    waiting.receipts[mid] = stuck_receipt(mid, "accepted")       # just sent, its turn not started yet
    lines = []
    assert oc_claude.wait(eid_of(), host=waiting, out=lines.append, max_s=5, sleep=nosleep, clock=Clock()) == \
        oc_backend.EXIT_RUNNING
    assert "accepted input awaiting its result" in lines[0]


def test_the_newest_inputs_withheld_is_never_delivered_not_effects_uncertain():
    P = lambda *a, **kw: oc_claude._seat_phase_typed(*a, **kw)[:2]
    for receipt in (stuck_receipt("m", "withheld"),
                    stuck_receipt("m", "withheld", released_by_operator={"disposition": "checked"})):
        phase, reasons = P(live(last_input_uuid="m"), receipt=receipt)
        assert phase == "attention" and "never delivered" in reasons[0]
        assert "effects uncertain" not in reasons[0] and "superseded" not in reasons[0]
    assert P(live(last_input_uuid="m"), receipt=stuck_receipt("m", "uncertain"))[1] == [
        "its newest input never completed (receipt uncertain); effects uncertain"]   # unchanged


def test_the_steer_gate_names_a_stuck_input_and_still_steers_the_new_message():
    record = live(last_input_uuid="m", pending_message_uuids=["m"])
    assert oc_steer.claude_gate(record) == ("steer", "mid-turn: answering an accepted message")   # unchanged
    verdict, reason = oc_steer.claude_gate(record, stuck=[stuck_receipt("m", "withheld")])
    assert verdict == "steer" and "was never delivered" in reason and RELEASE in reason
    verdict, reason = oc_steer.claude_gate(record, stuck=[stuck_receipt("m", "uncertain")])
    assert verdict == "steer" and "may not have reached" in reason and RELEASE in reason


def test_steering_a_conductor_whose_last_input_was_withheld_says_so_and_delivers_the_steer(steer_env):
    eid, rec = conductor(steer_env)
    steer_env.host.auto_ack = False                               # the stuck input stays as adoption left it
    stuck = str(uuid.uuid4())
    steer_env.host.receipts[stuck] = stuck_receipt(stuck, "withheld")
    rec.update(pending_message_uuids=[stuck], last_input_uuid=stuck)
    code, out = steer(steer_env)
    assert code == 0, out
    assert "was never delivered" in out and stuck in out and RELEASE in out
    assert steer_env.host.steered == [MESSAGE] and steer_env.host.sent == []      # the steer; nothing resent
    assert "✅ delivered" in out


def test_steering_a_conductor_whose_last_input_was_uncertain_warns_on_one_line_in_compact_receipt(steer_env):
    eid, rec = conductor(steer_env)
    steer_env.host.auto_ack = False
    stuck = str(uuid.uuid4())
    steer_env.host.receipts[stuck] = stuck_receipt(stuck, "uncertain")
    rec.update(pending_message_uuids=[stuck], last_input_uuid=stuck)
    code, out = steer(steer_env)
    assert code == 0, out
    warn_lines = [line for line in out.splitlines() if "may not have reached" in line]
    assert len(warn_lines) == 1
    assert warn_lines[0].lstrip().startswith("⚠️ ") and stuck in warn_lines[0] and RELEASE in warn_lines[0]
    assert f"resolve {eid} {RELEASE}" in warn_lines[0]
    assert "✅ delivered" in out
    assert "=" * 10 not in out and "-" * 10 not in out and "Max quota" not in out
