"""Shared status delivery: exact, read-only, no silence rule and unchanged native wait outcomes."""
from __future__ import annotations

import io
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
import oc_stream_status as status
import oc_seat as seat
import oc_running as running


def stream(**fields):
    return {"schema": 2, "session_id": "ses_test", "exchange_id": "epoch:123", "proxy_attempt": 1,
            "call_id": "prepared-call", "relay_phase": "normal_end", "relay_end_at_ms": 1000,
            "as_of_ms": 50_000_000, "unresolved": True, "coverage": ["native_binding_absent"], **fields}


def payload(*streams, **fields):
    return {"schema": 2, "now": 100, "sessions": {}, "streams": list(streams),
            "observation": {"worker_state": "observing", "as_of_ms": 50_000_000, "coverage": []}, **fields}


def test_bound_independent_phases_unbound_exact_ids_and_old_facts_have_no_age_filter():
    bound = stream(native_step={"assistant_message_id": "msg_own"}, native_attempt={"start_event_id": "evt_attempt"},
                   provider_phase="open", step_phase="open", native_as_of_ms=2000,
                   tools={"phase": "settled", "streaming": 0, "running": 0, "completed": 5, "error": 0}, coverage=[])
    line = status.format_stream(bound)
    for word in ("relay ended", "prepared-call", "epoch:123", "upstream attempt 1", "msg_own@evt_attempt",
                 "provider phase open", "5 settled", "step open", "native as of", "relay end", "as of", "observation only"):
        assert word in line
    assert "native step binding unavailable" in status.format_stream(stream())
    assert status.observation_lines(payload(stream()), "ses_test")
    assert status.observation_lines(payload(stream(unresolved=False)), "ses_test") == []
    assert status.observation_lines(payload(stream(session_id="ses_other")), "ses_test") == []


def test_concurrent_retries_are_not_a_session_slot_or_an_old_attempt():
    a = {"phase": "backoff", "attempt": 1, "proxy_attempt": 1, "exchange_id": "a", "next_try_at": 105, "updated": 1}
    b = {**a, "exchange_id": "b"}
    recovered = {**a, "phase": "recovered", "attempt": 2, "proxy_attempt": 2, "next_try_at": None, "updated": 2}
    rows = [stream(exchange_id="a", retry=a), stream(exchange_id="a", proxy_attempt=2, retry=recovered), stream(exchange_id="b", retry=b)]
    lines = status.retry_lines(payload(*rows), "ses_test", since=90)
    assert len(lines) == 1 and "exchange b" in lines[0] and "next in 5s" in lines[0]


def test_restart_with_unreadable_checkpoint_is_explicit_even_without_retained_rows(tmp_path):
    from stream_observation import ObservationStore
    store = ObservationStore(tmp_path / "proxy")
    store.state_dir.mkdir()
    store.legacy_path.write_text("{truncated")
    restarted = ObservationStore(store.state_dir)
    restarted._load()
    restarted.health = {**restarted.health, "worker_state": "observing"}
    assert "persistence_read_error" in status.observation_lines(restarted.snapshot("ses_new"), "ses_new")[0]
