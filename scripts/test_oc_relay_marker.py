"""The lean surfaces' one relay marker: when it shows, what it says, and what stays behind --relay."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_relay_marker as marker

NOW_S = 100_000
MIN = 60_000


def reply(ago_ms, *, kind="final", unresolved=True, session="ses_a", **fields):
    semantic = {"final": {"terminal_type": "response.completed", "provider_call_ids": [], "item_ids": ["msg_1"]},
                "tool call": {"terminal_type": "response.completed", "provider_call_ids": ["call_1"], "item_ids": ["fc_1"]},
                "unknown": {"coverage": "pending"}}[kind]
    return {"session_id": session, "exchange_id": f"e:{ago_ms}", "proxy_attempt": 1, "relay_phase": "normal_end",
            "relay_end_at_ms": NOW_S * 1000 - ago_ms, "unresolved": unresolved, "semantic": semantic,
            "coverage": ["native_binding_coverage_gap"], **fields}


def status(*streams, worker_state="observing", coverage=()):
    return {"schema": 2, "now": NOW_S, "sessions": {}, "streams": list(streams),
            "observation": {"worker_state": worker_state, "coverage": list(coverage), "as_of_ms": NOW_S * 1000}}


def test_nothing_to_say_is_none():
    assert marker.relay_marker(status(), "ses_a") is None
    assert marker.relay_marker(None, "ses_a") is None
    assert marker.relay_marker(status(reply(30 * MIN, session="ses_b")), "ses_a") is None


def test_final_reply_marks_after_two_minutes():
    assert marker.relay_marker(status(reply(1 * MIN)), "ses_a") is None
    assert marker.relay_marker(status(reply(3 * MIN)), "ses_a") == "⚠ final reply reached proxy 3m ago, turn still open"

def test_completed_settled_open_step_remains_visible_after_provider_return():
    open_step = reply(3 * MIN, kind="tool call", unresolved=False, step_unresolved=True,
        resolved_by="native_provider_return", provider_phase="returned", step_phase="open",
        tools={"phase": "settled"})
    assert marker.relay_marker(status(open_step), "ses_a") == "⚠ tool-call reply reached proxy 3m ago, turn still open"
    assert marker.relay_count(status(open_step), "ses_a") == 1
    assert marker.relay_marker(status({**open_step, "step_unresolved": False, "step_phase": "ended"}), "ses_a") is None


def test_tool_call_reply_waits_out_a_long_tool():
    assert marker.relay_marker(status(reply(12 * MIN, kind="tool call")), "ses_a") is None
    assert marker.relay_marker(status(reply(16 * MIN, kind="tool call")), "ses_a") == \
        "⚠ tool-call reply reached proxy 16m ago, turn still open"


def test_unparsed_reply_kind_uses_the_middle_threshold():
    assert marker.relay_marker(status(reply(4 * MIN, kind="unknown")), "ses_a") is None
    assert marker.relay_marker(status(reply(130 * MIN, kind="unknown")), "ses_a") == \
        "⚠ reply reached proxy 2h10m ago, turn still open"


def test_bad_relay_end_marks_after_a_minute():
    bad = reply(2 * MIN, relay_phase="write_error")
    assert marker.relay_marker(status(bad), "ses_a") == "⚠ reply relay ended in write_error 2m ago, turn still open"


def test_streaming_or_a_resolved_newest_reply_says_nothing():
    old = [reply(90 * MIN - n, kind="tool call") for n in range(80)]
    streaming = {"session_id": "ses_a", "exchange_id": "e:now", "relay_end_at_ms": None, "unresolved": False}
    assert marker.relay_marker(status(*old, streaming), "ses_a") is None
    assert marker.relay_marker(status(*old, reply(20 * MIN, unresolved=False)), "ses_a") is None
    retried = {**streaming, "retry": {"phase": "retried"}}
    assert marker.relay_marker(status(*old, retried), "ses_a").startswith("⚠ tool-call reply reached proxy 1h29m ago")


def test_eighty_unresolved_ends_make_one_marker():
    rows = [reply((100 - n) * MIN, kind="tool call") for n in range(80)]
    text = marker.relay_marker(status(*rows), "ses_a")
    assert text == "⚠ tool-call reply reached proxy 21m ago, turn still open"
    assert marker.relay_count(status(*rows), "ses_a") == 80


def test_observer_note_only_when_not_observing():
    assert marker.observer_note(status()) is None
    assert marker.observer_note(status(coverage=["proxy_restart_coverage_gap", "native_file_replaced"])) is None
    assert marker.observer_note(None) is None
    assert marker.observer_note(status(worker_state="unavailable", coverage=["proxy_unavailable"])) == \
        "proxy observation unavailable (proxy_unavailable): relay markers cannot show"
    assert marker.observer_note({"sessions": {}}).startswith("proxy observation unavailable (no stream status)")


def test_backoff_note_is_short():
    backing_off = {"session_id": "ses_a", "exchange_id": "x", "proxy_attempt": 3, "relay_end_at_ms": None,
                   "retry": {"phase": "backoff", "attempt": 3, "max_retries": 10, "next_try_at": NOW_S + 40}}
    assert marker.backoff_note(status(backing_off), "ses_a") == "⏸ proxy backoff 3/10 · next 40s"
    assert marker.backoff_note(status(reply(5 * MIN)), "ses_a") is None


def test_info_default_is_lean_and_relay_is_the_exact_list():
    rows = [reply((30 - n) * MIN) for n in range(20)]
    payload = status(*rows, coverage=["proxy_restart_coverage_gap"])
    lean = marker.info_lines(payload, "ses_a")
    assert lean == ["⚠ final reply reached proxy 11m ago, turn still open"]
    full = marker.info_lines(payload, "ses_a", full=True)
    assert sum("relay ended" in line for line in full) == 20
    assert any("proxy_restart_coverage_gap" in line for line in full)


def test_footer_names_the_marker_once_and_the_observer_when_down():
    assert marker.relay_footer(["  ses_a · busy · x"], status()) == []
    footer = marker.relay_footer(["  a · ⚠ final reply reached proxy 3m ago, turn still open"] * 3, status())
    assert len(footer) == 1 and "seat info SID --relay" in footer[0]
    down = marker.relay_footer([], status(worker_state="failed"))
    assert down == ["note: proxy observation unavailable (observer_failed): relay markers cannot show"]
