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


def test_private_status_override_single_request_and_unknown_is_not_empty(monkeypatch):
    calls = []
    monkeypatch.setenv("OC_PROXY_URL", "http://127.0.0.1:49772/")
    class Response(io.BytesIO):
        pass
    def get(url, timeout):
        calls.append((url, timeout))
        return Response(json.dumps(payload(stream())).encode())
    monkeypatch.setattr(status.urllib.request, "urlopen", get)
    result = status.read_status("ses_test", timeout=1)
    assert calls == [("http://127.0.0.1:49772/_proxy/status?session=ses_test", 1)]
    assert result["streams"][0]["exchange_id"] == "epoch:123"
    monkeypatch.setattr(status.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    unavailable = status.read_status()
    assert unavailable["observation"]["coverage"] == ["proxy_unavailable"]
    assert "unavailable" in status.observation_lines(unavailable, "ses_test")[0]
    assert "legacy_or_missing" in status.observation_lines({"sessions": {}}, "ses_test")[0]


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


@pytest.mark.parametrize("phase,code", [("running", 2), ("unknown", 5), ("done", 0), ("superseded", 9), ("manager_failed", 4)])
def test_wait_open_returns_print_one_marker_for_an_old_fact_without_changing_codes_or_sleep(monkeypatch, capsys, phase, code):
    sleeps, proxy_reads, phase_reads = [], [], []
    monkeypatch.setattr(seat.time, "sleep", sleeps.append)
    monkeypatch.setattr(seat, "proxy_retry_state", lambda sid: proxy_reads.append(sid) or payload(stream(), now=10_000))
    messages = [{"type": "assistant", "id": "msg", "time": {"created": 200, "completed": 300},
                 "tokens": {"input": 1, "output": 1, "cache": {"read": 0, "write": 0}}, "cost": 0},
                {"type": "idle", "outcome": "failed" if phase == "manager_failed" else "succeeded"}]
    def wait(sid):
        phase_reads.append(sid)
        return ("done" if phase in ("done", "manager_failed") else phase, messages, "fixture")
    monkeypatch.setattr(seat, "wait_phase", wait)
    monkeypatch.setattr(seat, "oc_request", lambda *a, **k: (200, {"id": "ses_test", "time": {"created": 100},
                        "metadata": {"fork_source": "manager"} if phase == "manager_failed" else {}}))
    result = seat.do_wait("ses_test", -1, superseded=(lambda: "handed over") if phase == "superseded" else None)
    assert result == code
    assert sleeps == [3] and proxy_reads == ["ses_test"]
    assert len(phase_reads) == (0 if phase == "superseded" else 1)
    out = capsys.readouterr().out
    assert "relay ended" not in out and "observation only" not in out
    if phase not in ("done", "manager_failed"):
        assert "✅" not in out
        assert out.count("turn still open") == 1 and "⚠ reply reached proxy 2h46m ago, turn still open" in out
    else:
        assert "turn still open" not in out


def test_wait_gone_prints_no_relay_line(monkeypatch, capsys):
    monkeypatch.setattr(seat.time, "sleep", lambda _: None)
    monkeypatch.setattr(seat, "proxy_retry_state", lambda _: payload(stream(), now=10_000))
    monkeypatch.setattr(seat, "wait_phase", lambda _: ("gone", [], "fixture gone"))
    with pytest.raises(SystemExit):
        seat.do_wait("ses_test", 5)
    out = capsys.readouterr().out
    assert "relay ended" not in out and "turn still open" not in out


def test_busy_healthy_tool_phase_is_not_a_relay_ending_or_an_early_return(monkeypatch, capsys):
    monkeypatch.setattr(seat.time, "sleep", lambda _: None)
    monkeypatch.setattr(seat, "proxy_retry_state", lambda _: payload(stream(unresolved=False, provider_phase="returned",
                                     step_phase="open", tools={"phase": "pending", "running": 2})))
    monkeypatch.setattr(seat, "wait_phase", lambda _: ("running", [], ""))
    assert seat.do_wait("ses_test", -1) == 2
    assert "relay ended" not in capsys.readouterr().out


def test_info_prints_shared_fact_before_native_session_or_history_can_block(monkeypatch, capsys):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    monkeypatch.setattr(seat, "resolve_sid", lambda sid: sid)
    monkeypatch.setattr(seat, "proxy_retry_state", lambda _: payload(stream()))
    def native(*a, **k):
        entered.set()
        assert release.wait(5)
        return 200, {"id": "ses_test", "metadata": {}, "time": {"created": 100}}
    monkeypatch.setattr(seat, "oc_request", native)
    monkeypatch.setattr(seat, "oc_status", lambda: (True, {"ses_test": "busy"}))
    monkeypatch.setattr(seat, "oc_messages", lambda _: [])
    def run():
        seat.cmd_info(SimpleNamespace(sid="ses_test", tail=10, relay=True)); finished.set()
    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert entered.wait(5)
        assert status.format_stream(stream()) in capsys.readouterr().out
        assert not finished.is_set()
    finally:
        release.set(); thread.join(5)
    assert finished.is_set()


def test_info_prints_before_native_resolver_inventory_and_rereads_only_a_corrected_handle(monkeypatch, capsys):
    calls = []
    def proxy(sid):
        calls.append(sid)
        return payload(stream())
    def resolver(sid):
        # This is the first native read on the real resolver path, not a mocked-away dependency.
        assert status.format_stream(stream()) in capsys.readouterr().out
        return sid
    monkeypatch.setattr(seat, "proxy_retry_state", proxy)
    monkeypatch.setattr(seat, "resolve_sid", resolver)
    monkeypatch.setattr(seat, "oc_request", lambda *a, **k: (404, {}))
    with pytest.raises(SystemExit):
        seat.cmd_info(SimpleNamespace(sid="ses_test", tail=1, relay=True))
    assert calls == ["ses_test"]
    monkeypatch.setattr(seat, "resolve_sid", lambda _: "ses_test")
    with pytest.raises(SystemExit):
        seat.cmd_info(SimpleNamespace(sid="ses_prefix", tail=1, relay=True))
    assert calls[-2:] == ["ses_prefix", "ses_test"]


def test_boom_running_and_shared_recent_rows_carry_one_marker_without_histories(monkeypatch):
    session = {"id": "ses_test", "agent": "test", "model": {"providerID": "openai", "id": "gpt-test"},
               "metadata": {"kind": "seat"}, "time": {"created": 1, "updated": 2}, "title": "fixture"}
    from engine.meta.rules import ViewEntries
    inventory = ViewEntries([session])
    entry = next(iter(inventory.groups.values()))
    monkeypatch.setattr(seat, "oc_messages", lambda *a: pytest.fail("lean view must not read history"))
    fact = payload(*[stream(exchange_id=f"epoch:{n}", relay_end_at_ms=1000 + n) for n in range(40)], now=10_000)
    recent = running.render_lean_entry(inventory, entry, True, {"ses_test": "busy"}, proxy=fact)
    active = running.render_running({"ses_test": {"type": "running"}}, [session], proxy=fact)
    assert len(recent) == 2 and recent[1].count("turn still open") == 1 and "relay ended" not in recent[1]
    assert active.count("turn still open") == 1 and active.count("seat info SID --relay") == 1  # marker, then its key
    assert "relay ended" not in active and "observation only" not in active
    idle = running.render_lean_entry(inventory, entry, True, {}, proxy=fact)
    assert "turn still open" not in idle[1]
    down = {"schema": 2, "streams": [], "sessions": {},
            "observation": {"worker_state": "unavailable", "coverage": ["proxy_unavailable"]}}
    unavailable = running.render_running({"ses_test": {}, "ses_other": {}}, [session], proxy=down)
    assert unavailable.count("proxy observation unavailable (proxy_unavailable)") == 1


def test_relay_status_and_info_do_not_wait_for_parser_or_native_enrichment_barriers(monkeypatch, tmp_path, capsys):
    """§7.1 architectural fixture: real relay/status/info owners, both observers held, explicit release."""
    from test_oc_payload_proxy import memory_relay, proxy
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
    from stream_observation import ObservationStore, ResponseObserver
    store = ObservationStore(tmp_path / "proxy").start()
    parser_entered, release_parser = threading.Event(), threading.Event()
    native_entered, release_native = threading.Event(), threading.Event()
    relay_returned, info_returned = threading.Event(), threading.Event()
    original = ResponseObserver.feed
    def parser(self, data):
        parser_entered.set()
        assert release_parser.wait(5)
        return original(self, data)
    monkeypatch.setattr(ResponseObserver, "feed", parser)
    terminal = b'data: {"type":"response.completed","response":{"id":"resp_fixture"}}\n\n'
    relay, _, _ = memory_relay(monkeypatch, store, chunks=[terminal])
    writer = relay.wfile
    def forward():
        relay._forward(); relay_returned.set()
    def read_proxy(_):
        relay.wfile = io.BytesIO(); relay.path = "/_proxy/status?session=ses_memory"
        relay._status_endpoint()
        return json.loads(relay.wfile.getvalue())
    def native(*a, **k):
        native_entered.set()
        assert release_native.wait(5)
        return 200, {"id":"ses_memory", "metadata":{}, "time":{"created":100}}
    monkeypatch.setattr(seat, "proxy_retry_state", read_proxy)
    monkeypatch.setattr(seat, "resolve_sid", lambda sid: sid)
    monkeypatch.setattr(seat, "oc_request", native)
    monkeypatch.setattr(seat, "oc_status", lambda: (True, {"ses_memory":"busy"}))
    monkeypatch.setattr(seat, "oc_messages", lambda _: [])
    def info():
        seat.cmd_info(SimpleNamespace(sid="ses_memory", tail=1, relay=True)); info_returned.set()
    forwarder, reader = threading.Thread(target=forward), threading.Thread(target=info)
    forwarder.start()
    try:
        assert relay_returned.wait(5)
        reader.start()
        assert native_entered.wait(5)
        out = capsys.readouterr().out
        assert "relay ended" in out and "native step binding unavailable" in out
        assert parser_entered.wait(5) and not info_returned.is_set()
        assert writer.writes == [f"{len(terminal):X}\r\n".encode()+terminal+b"\r\n", b"0\r\n\r\n"]
    finally:
        release_parser.set(); release_native.set()
        forwarder.join(5)
        if reader.ident:
            reader.join(5)
        store.stop(); store.worker.join(5)
    assert relay_returned.is_set() and info_returned.is_set()
    assert store.parsers[next(iter(store.parsers))].snapshot()["terminal_type"] == "response.completed"


def test_restart_is_silent_for_new_work_not_for_retained_facts_or_failed_observer(tmp_path):
    """OS-19: restart qualification stays with the old row, never every session."""
    from test_oc_stream_observation import exchange, frame
    from stream_observation import ObservationStore
    original = ObservationStore(tmp_path / "proxy")
    old = exchange(original, session="ses_old", data=frame("response.completed"))
    original._persist()
    restarted = ObservationStore(tmp_path / "proxy")
    restarted._load(); restarted._tail_native(); restarted._reduce()
    restarted.health = {**restarted.health, "worker_state": "observing"}
    assert status.observation_lines(restarted.snapshot("ses_new"), "ses_new") == []
    lines = status.observation_lines(restarted.snapshot("ses_old"), "ses_old")
    assert len(lines) == 1 and old.base["exchange_id"] in lines[0]
    assert "proxy_restart" in lines[0] and "native_generation_gap" in lines[0]
    restarted._persist()
    again = ObservationStore(tmp_path / "proxy"); again._load(); again._tail_native(); again._reduce()
    again.health = {**again.health, "worker_state": "observing"}
    assert status.observation_lines(again.snapshot("ses_new"), "ses_new") == []
    again.health = {**again.health, "worker_state": "failed", "coverage": ["observer_worker_error"],
        "worker_failure": {"exception_type": "RuntimeError", "location": "_run.native_read", "failed_at_ms": 1000}}
    failed_line = status.observation_lines(again.snapshot("ses_new"), "ses_new")[0]
    assert "observer_worker_error" in failed_line and "cause RuntimeError at _run.native_read" in failed_line
    assert "failed 1970-01-01T00:00:01.000Z" in failed_line


def test_restart_with_unreadable_checkpoint_is_explicit_even_without_retained_rows(tmp_path):
    from stream_observation import ObservationStore
    store = ObservationStore(tmp_path / "proxy")
    store.state_dir.mkdir()
    store.legacy_path.write_text("{truncated")
    restarted = ObservationStore(store.state_dir)
    restarted._load()
    restarted.health = {**restarted.health, "worker_state": "observing"}
    assert "persistence_read_error" in status.observation_lines(restarted.snapshot("ses_new"), "ses_new")[0]
