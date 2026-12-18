"""The lean surfaces' one relay marker: a pure formatter of the proxy's own reported facts.

Display only: nothing here waits, wakes, retries, applies duration thresholds or decides a hang.
Every displayed field -- the reply kind, the phase, the end time, the unresolved status -- comes
from the proxy payload's own reported values, and an absent proxy clock yields no age at all.
"""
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


def status(*streams, worker_state="observing", coverage=(), now=NOW_S):
    observation = {"worker_state": worker_state, "coverage": list(coverage)}
    payload = {"schema": 2, "sessions": {}, "streams": list(streams), "observation": observation}
    if now is not None:
        payload["now"] = now
        observation["as_of_ms"] = now * 1000
    return payload


def test_now_ms_is_the_proxy_clock_or_none_never_a_local_fallback():
    assert marker.now_ms({"now": NOW_S}) == NOW_S * 1000
    assert marker.now_ms({"observation": {"as_of_ms": 1_500.0}}) == 1_500.0
    assert marker.now_ms({"now": True}) is None
    assert marker.now_ms({"now": "100000"}) is None
    assert marker.now_ms({}) is None
    assert marker.now_ms(None) is None


def test_the_removed_window_thresholds_are_gone():
    for name in ("TEXT_REPLY_S", "UNKNOWN_REPLY_S", "TOOL_REPLY_S", "ABNORMAL_S", "MARKER_KEY"):
        assert not hasattr(marker, name), f"{name} was a duration heuristic and must stay removed"


def test_nothing_to_say_is_none():
    assert marker.relay_marker(status(), "ses_a") is None
    assert marker.relay_marker(None, "ses_a") is None
    assert marker.relay_marker(status(reply(30 * MIN, session="ses_b")), "ses_a") is None


def test_an_ended_unresolved_final_reply_is_one_factual_marker_at_any_age():
    assert marker.relay_marker(status(reply(30_000)), "ses_a") == "⚠ proxy final reply ended 30s ago (unresolved)"
    assert marker.relay_marker(status(reply(3 * MIN)), "ses_a") == "⚠ proxy final reply ended 3m ago (unresolved)"
    assert marker.relay_marker(status(reply(130 * MIN)), "ses_a") == "⚠ proxy final reply ended 2h10m ago (unresolved)"


def test_tool_call_and_unparsed_replies_are_named_from_the_proxys_own_semantic():
    assert marker.relay_marker(status(reply(12 * MIN, kind="tool call")), "ses_a") == \
        "⚠ proxy tool-call reply ended 12m ago (unresolved)"
    assert marker.relay_marker(status(reply(130 * MIN, kind="unknown")), "ses_a") == \
        "⚠ proxy reply ended 2h10m ago (unresolved)"


def test_completed_settled_open_step_remains_visible_after_provider_return():
    open_step = reply(3 * MIN, kind="tool call", unresolved=False, step_unresolved=True,
                      resolved_by="native_provider_return", provider_phase="returned", step_phase="open",
                      tools={"phase": "settled"})
    assert marker.relay_marker(status(open_step), "ses_a") == \
        "⚠ proxy tool-call reply ended 3m ago (step_unresolved)"
    assert marker.relay_count(status(open_step), "ses_a") == 1
    assert marker.relay_marker(status({**open_step, "step_unresolved": False, "step_phase": "ended"}), "ses_a") is None


def test_a_bad_relay_phase_is_reported_raw_from_the_payload():
    bad = reply(2 * MIN, relay_phase="write_error")
    assert marker.relay_marker(status(bad), "ses_a") == "⚠ proxy relay_phase=write_error 2m ago"
    assert marker.relay_count(status(bad), "ses_a") == 1


def test_no_reported_clock_means_no_age_and_at_ms_supplies_one():
    no_clock = status(reply(3 * MIN), now=None)
    assert marker.relay_marker(no_clock, "ses_a") == "⚠ proxy final reply ended (unresolved)"
    assert marker.relay_marker(no_clock, "ses_a", at_ms=NOW_S * 1000) == \
        "⚠ proxy final reply ended 3m ago (unresolved)"


def test_streaming_or_a_resolved_newest_reply_says_nothing():
    old = [reply(90 * MIN - n, kind="tool call") for n in range(80)]
    streaming = {"session_id": "ses_a", "exchange_id": "e:now", "relay_end_at_ms": None, "unresolved": False}
    assert marker.relay_marker(status(*old, streaming), "ses_a") is None
    assert marker.relay_marker(status(*old, reply(20 * MIN, unresolved=False)), "ses_a") is None
    retried = {**streaming, "retry": {"phase": "retried"}}
    assert marker.relay_marker(status(*old, retried), "ses_a") == \
        "⚠ proxy tool-call reply ended 1h29m ago (unresolved)"


def test_eighty_unresolved_ends_make_one_marker_for_the_newest():
    rows = [reply((100 - n) * MIN, kind="tool call") for n in range(80)]
    text = marker.relay_marker(status(*rows), "ses_a")
    assert text == "⚠ proxy tool-call reply ended 21m ago (unresolved)"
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
    payload = status(*rows)
    lean = marker.info_lines(payload, "ses_a")
    assert lean == ["⚠ proxy final reply ended 11m ago (unresolved)"]
    full = marker.info_lines(payload, "ses_a", full=True)
    assert sum("relay ended" in line for line in full) == 20
    assert any("native_binding_coverage_gap" in line for line in full)


def test_footer_names_the_marker_once_and_the_observer_when_down():
    assert marker.relay_footer(["  ses_a · busy · x"], status()) == []
    footer = marker.relay_footer(["  a · ⚠ proxy final reply ended 3m ago (unresolved)"] * 3, status())
    assert len(footer) == 1 and "/_proxy/status?session=SID" in footer[0]
    assert "seat info" not in footer[0]
    down = marker.relay_footer([], status(worker_state="failed"))
    assert down == ["note: proxy observation unavailable (observer_failed): relay markers cannot show"]
