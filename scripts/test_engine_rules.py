"""W1-F1: canonical lifecycle delegation and normative program status precedence."""
import pytest

import session_card
from engine.meta import rules
from fixtures.w1_fixtures import make_card1


@pytest.mark.parametrize("lifecycle,pause,turn_live,card,quick,want", [
    ({"sealed": "completed"}, {"unknown": "unread"}, True, None, "running", "sealed"),
    ({}, {"unknown": "unread", "in_force": True}, True, None, "running", "UNKNOWN"),
    ({}, {"in_force": True}, True, None, "running", "paused"),
    ({}, None, True, {"state": "done"}, "done", "running"),
    ({}, None, False, {"state": "halted"}, "done", "halted"),
    ({}, None, False, None, "seeded", "running"),
    ({}, None, False, None, "done", "done"),
    ({}, None, False, None, None, "UNKNOWN"),
])
def test_program_status_eight_rows(lifecycle, pause, turn_live, card, quick, want):
    assert rules.program_status(lifecycle, pause=pause, turn_live=turn_live, open_legs=turn_live,
                                card=card, quick_state=quick) == want


@pytest.mark.parametrize("generation,code,detail,want", [
    (0, "launch_failed", {"has_run_dir": False}, ("ended", "launch_failed")),
    (0, "launch_failed", {}, ("ended", "launch_failed")),
    (0, "launch_failed", {"has_run_dir": True}, ("closed", None)),
    (2, "launch_failed", {"has_run_dir": True}, ("closed", None)),
    (1, "launch_failed", {"has_run_dir": False}, ("closed", None)),
    (1, "launch_blocked", {}, ("closed", None)),
])
def test_lifecycle_failed_launch_matrix(generation, code, detail, want):
    card = make_card1("cc-81818181-8181-4181-8181-00000000000b", owner_gone=True, generation=generation,
                      faults=[{"code": code, "detail": detail}])
    assert rules.session_state(card) == session_card.lifecycle_state(card) == want


@pytest.mark.parametrize("phase", ["done", "attention", "starting", "running", "recovering", "waiting"])
@pytest.mark.parametrize("native_id", [None, "native-agy-one"])
def test_lifecycle_neon_attachment_and_live_precedence(phase, native_id):
    # Only closed native owners are absence evidence; live phases always win.
    gone = phase in ("done", "attention")
    card = make_card1("agy-92929292-9292-4292-8292-00000000000c", phase=phase, native_id=native_id, owner_gone=gone)
    want = (("ended", "no_native_id") if native_id is None else ("closed", None)) if gone else (
        ("starting", None) if phase == "starting" else ("open", None))
    assert rules.session_state(card) == session_card.lifecycle_state(card) == want


def test_lifecycle_fixture_defaults_and_direct_delegation(monkeypatch):
    assert rules.session_state(make_card1("agy-92929292-9292-4292-8292-00000000000c", owner_gone=True)) == ("closed", None)
    assert make_card1("ses_one")["generation"] is None
    calls = []

    def lifecycle(card, **kwargs):
        calls.append((card, kwargs))
        return "ended", "fixture"

    monkeypatch.setattr(session_card, "lifecycle_state", lifecycle)
    assert rules.session_state(None, archived=True, fresh_socket_gone=True) == ("ended", "fixture")
    assert calls == [(None, {"archived": True, "fresh_socket_gone": True})]


def test_h19_rules_backend_of_refuses_malformed_prefixed_ids_and_bare_uuids():
    """WO-2/F3: the meta layer's backend classifier is the one session codec, with no OpenCode catch-all."""
    for bad in ("cc-not-a-uuid", "agy-not-a-uuid", "264034ef-5869-4883-96a3-67129eb9dfbe"):
        with pytest.raises(ValueError):
            rules.backend_of(bad)
    assert rules.backend_of("ses_a") == "opencode"
    assert rules.backend_of("cc-12345678-1234-4234-8234-1234567890ab") == "claude"
