"""Deterministic Responses/parser/identity fixtures; never talk to a native service."""
from __future__ import annotations

import gzip
import json
import sys
import threading
import uuid
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
from stream_observation import ObservationStore, ResponseObserver, FINGERPRINT, request_facts


def frame(typ, **data):
    return ("data: " + json.dumps({"type": typ, **data}, ensure_ascii=False) + "\n\n").encode()


def metadata(kind="primary", *, epoch=None, generation=None, call=None):
    return {"x-oc-observe-schema": "2", "x-oc-observe-kind": kind,
            "x-oc-observe-native-epoch": epoch or str(uuid.uuid4()),
            "x-oc-observe-plugin-generation": generation or str(uuid.uuid4()),
            "x-oc-observe-call-id": call or str(uuid.uuid4()), "x-oc-observe-agent": "test",
            "x-oc-observe-model": "openai/gpt-test#xhigh", "x-oc-observe-native-state": "observing"}


def exchange(store, headers=None, *, session="ses_test", body=b"{}", end=True, at=None, data=None,
             route="openai", path="/openai/v1/responses"):
    headers = metadata() if headers is None else headers
    w = store.open_exchange(headers=headers, session=session, route=route, model="wire-model",
                            original_body=body, started_at_ms=at or store.clock(), path=path)
    w.attempt(1)
    w.response(200, [("content-type", "text/event-stream")])
    if data is not None:
        w.chunk(data, True)
    if end:
        w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
    drain(store)
    return w


def drain(store):
    while not store.jobs.empty():
        store._consume(*store.jobs.get())
    store._reduce()


def native(w, typ, seq, *, mid="msg_test", event_id=None, **fields):
    return {"schema": 2, "source": "native", "native_epoch": w.base["native_epoch"],
            "plugin_generation": w.base["plugin_generation"], "type": "session." + typ,
            "event_id": event_id or f"evt_{seq}", "session_id": w.base["session_id"],
            "assistant_message_id": mid, "aggregate_id": w.base["session_id"], "aggregate_seq": seq,
            "created": w.base["started_at_ms"] + seq, "observed_at_ms": w.base["started_at_ms"] + seq,
            **fields}


def row(store, w):
    return next(r for r in store.snapshot()["streams"] if r["exchange_id"] == w.base["exchange_id"] and r["proxy_attempt"] == w.cell["proxy_attempt"])


def test_terminal_is_typed_not_usage_or_words_and_usage_missing_is_not_zero():
    p = ResponseObserver("text/event-stream")
    p.feed(frame("response.output_text.delta", delta='response.completed {"type":"error"}'))
    p.feed(frame("response.in_progress", response={"usage": {"input_tokens": 7}}))
    assert p.snapshot()["terminal_type"] is None
    p.feed(frame("response.completed", response={"id": "resp_test"}))
    result = p.finish()
    assert result["terminal_type"] == "response.completed" and result["usage"]["input_tokens"] == 7
    missing = ResponseObserver("text/event-stream")
    missing.feed(frame("response.completed"))
    assert "usage" not in missing.finish()


@pytest.mark.parametrize("typ", ["response.completed", "response.failed", "response.incomplete", "error"])
def test_all_native_terminal_types(typ):
    p = ResponseObserver("text/event-stream")
    p.feed(frame(typ, error={"code": "synthetic_code", "message": "SENTINEL_SECRET"}))
    assert p.finish()["terminal_type"] == typ
    assert "SENTINEL_SECRET" not in json.dumps(p.snapshot())


def test_every_boundary_utf8_crlf_comments_multiline_eof_tail_and_many_events():
    payload = (b": comment\r\nid: ignored\r\nevent: ignored\r\ndata: {\"type\":\"response.output_text.delta\",\r\n"
               + 'data: "delta":"秘密🙂"}\r\n\r\n'.encode()
               + frame("response.output_item.added", item={"type": "function_call", "id": "fc_item", "call_id": "call_provider", "arguments": "SENTINEL_SECRET"})
               + b'data: {"type":"response.completed","response":{"id":"resp_one"}}')
    baseline = None
    for cut in range(len(payload) + 1):
        p = ResponseObserver("text/event-stream", clock=lambda: 4)
        p.feed(payload[:cut]); p.feed(payload[cut:])
        result = p.finish()
        assert result["terminal_type"] == "response.completed"
        assert result["provider_call_ids"] == ["call_provider"] and result["item_ids"] == ["fc_item"]
        assert result["event_counts"]["response.output_text.delta"] == 1
        assert not any(s in json.dumps(result, ensure_ascii=False) for s in ("秘密", "🙂", "SENTINEL_SECRET", "arguments"))
        if baseline is None:
            baseline = result
        assert result == baseline
    p = ResponseObserver("text/event-stream", clock=lambda: 4)
    for b in payload:
        p.feed(bytes([b]))
    assert p.finish() == baseline


@pytest.mark.parametrize("encoding", ["identity", "gzip", "deflate", "raw-deflate"])
def test_observation_decoding_off_path_and_representation_counts(encoding):
    raw = frame("response.completed", response={"usage": {"input_tokens": 12, "input_tokens_details": {"cached_tokens": 10}}})
    wire = raw if encoding == "identity" else gzip.compress(raw) if encoding == "gzip" else zlib.compress(raw)
    if encoding == "raw-deflate":
        c = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        wire = c.compress(raw) + c.flush()
    p = ResponseObserver("text/event-stream", "deflate" if encoding == "raw-deflate" else encoding)
    for byte in wire:
        p.feed(bytes([byte]))
    result = p.finish()
    assert result["coverage"] == "complete" and result["decoded_bytes"] == len(raw)
    assert result["usage"] == {"input_tokens": 12, "cached_tokens": 10}


def test_unknown_and_corrupt_encoding_and_nonstream_json_are_qualified():
    p = ResponseObserver("text/event-stream", "br")
    p.feed(frame("response.completed"))
    assert p.finish()["coverage"] == "unsupported_encoding"
    p = ResponseObserver("text/event-stream", "gzip")
    p.feed(b"not-gzip SENTINEL_SECRET")
    assert p.finish()["coverage"] == "decode_error"
    p = ResponseObserver("application/json")
    p.feed(b'{"error":{"code":"fixture","message":"SENTINEL_SECRET"},"usage":{"input_tokens":3}}')
    result = p.finish()
    assert result["mode"] == "json" and result["usage"]["input_tokens"] == 3 and result["provider_error_code"] == "fixture"
    assert "SENTINEL_SECRET" not in json.dumps(result)


def test_usage_whitelist_and_original_request_fingerprints():
    original = json.dumps({"model": "model", "reasoning": {"effort": "medium", "secret": "SENTINEL_SECRET"},
                           "instructions": "SENTINEL_SECRET🙂", "tools": [{"name": "mock", "description": "SENTINEL_SECRET"}],
                           "input": [{"type": "configuration_update", "reasoning": {"effort": "xhigh"}}]}).encode()
    facts = request_facts(original, {"session-id": "ses_affinity"}, True)
    assert facts["reasoning"] == {"effort": "medium"} and facts["input_items"] == 1
    assert facts["fingerprint_scheme"] == FINGERPRINT and len(facts["prefix"]["tools"]) == 64
    assert "SENTINEL_SECRET" not in json.dumps(facts)
    assert facts["request_bytes"] == len(original)
    assert facts["request_chars"] == len(original.decode().encode("utf-16-le")) // 2
    p = ResponseObserver("application/json")
    p.feed(json.dumps({"usage": {"input_tokens": 20, "attribution": {"request_fields": {"tools": {"input_tokens": 4, "text": "SENTINEL_SECRET"}, "secret": "SENTINEL_SECRET"},
                   "items": {"secret-key": {"input_tokens": 5, "cached_tokens": 2, "text": "SENTINEL_SECRET"}}}}}).encode())
    result = p.finish()
    assert result["usage"]["by_field"] == {"tools": {"input_tokens": 4}}
    assert result["usage"]["by_items"] == {"count": 1, "input_tokens": 5, "cached_tokens": 2}
    assert "SENTINEL_SECRET" not in json.dumps(result)


def test_u35_input_start_binds_before_called_and_independent_phases(tmp_path):
    store = ObservationStore(tmp_path)
    w = exchange(store, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc_u35", "call_id": "call_u35", "arguments": "{"}))
    store.native_fact(native(w, "step.started", 1))
    store.native_fact(native(w, "tool.input.started", 2, provider_call_id="call_u35"))
    store._reduce()
    result = row(store, w)
    assert result["relay_phase"] == "normal_end" and result["provider_phase"] == "open"
    assert result["tools"] == {"phase": "pending", "streaming": 1, "running": 0, "completed": 0, "error": 0}
    assert result["native_attempt"]["start_event_id"] == "evt_1" and result["unresolved"]
    store.native_fact(native(w, "step.streamed", 3)); store._reduce()
    assert row(store, w)["provider_phase"] == "returned" and row(store, w)["step_phase"] == "open"
    assert not row(store, w)["unresolved"] and row(store, w)["tools"]["streaming"] == 1


@pytest.mark.parametrize("field,wire", [("item_id", frame("response.output_item.added", item={"id": "shared", "type": "reasoning"})),
                                       ("response_id", frame("response.completed", response={"id": "shared"})),
                                       ("provider_call_id", frame("response.output_item.added", item={"id": "fc", "type": "function_call", "call_id": "shared"}))])
def test_positive_witnesses_and_duplicates_never_time_join(tmp_path, field, wire):
    store = ObservationStore(tmp_path)
    headers = metadata()
    w = exchange(store, headers, data=wire)
    store.native_fact(native(w, "step.started", 1))
    store.native_fact(native(w, "reasoning.started", 2, **{field: "shared"}))
    store._reduce()
    assert row(store, w)["native_step"]["assistant_message_id"] == "msg_test"
    duplicate = exchange(store, headers, data=wire)
    assert duplicate.base["exchange_id"] != w.base["exchange_id"]
    assert row(store, w)["native_step"] is None and "native_binding_ambiguous" in row(store, w)["coverage"]
    store.native_fact(native(w, "step.started", 5, mid="msg_other"))
    store.native_fact(native(w, "reasoning.started", 6, mid="msg_other", **{field: "shared"}))
    store._reduce()
    assert row(store, w)["native_step"] is None


def test_no_witness_text_start_missing_metadata_auxiliary_and_execution_resolution(tmp_path):
    store = ObservationStore(tmp_path)
    primary = exchange(store, {}, data=frame("response.output_text.delta", delta="no-id"))
    assert row(store, primary)["native_step"] is None and row(store, primary)["unresolved"]
    for kind in ("title", "generate", "compaction"):
        auxiliary = exchange(store, metadata(kind), data=frame("response.completed"))
        assert not row(store, auxiliary)["unresolved"] and row(store, auxiliary)["resolved_by"] == "auxiliary_relay_end"
    witness = exchange(store, metadata(), end=False)
    store.native_fact(native(witness, "execution.succeeded", 10, assistant_message_id=None))
    store._reduce()
    assert not row(store, primary)["unresolved"]
    assert row(store, primary)["native_step"] is None and row(store, primary)["provider_phase"] == "unknown"


def test_reused_assistant_late_previous_attempt_arrival_with_barriers(tmp_path):
    store = ObservationStore(tmp_path)
    headers = metadata()
    old = exchange(store, headers, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc_old", "call_id": "call_old"}))
    new = exchange(store, {**headers, "x-oc-observe-call-id": str(uuid.uuid4())}, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc_new", "call_id": "call_new"}))
    older_ready, newer_seen, release_old = threading.Event(), threading.Event(), threading.Event()
    def delayed_source():
        older_ready.set()
        assert release_old.wait(5)
        store.offer("native", native(old, "step.streamed", 3))
        store.offer("native", native(old, "step.ended", 4))
    producer = threading.Thread(target=delayed_source)
    producer.start()
    assert older_ready.wait(5)
    for event in (native(old, "step.started", 1), native(old, "tool.input.started", 2, provider_call_id="call_old"),
                  native(new, "step.started", 5), native(new, "tool.input.started", 6, provider_call_id="call_new")):
        store.offer("native", event)
    drain(store)
    newer_seen.set()
    assert row(store, new)["provider_phase"] == "open"
    release_old.set(); producer.join(5); assert not producer.is_alive()
    drain(store)
    assert row(store, old)["provider_phase"] == "returned"
    assert row(store, new)["provider_phase"] == "open" and row(store, new)["unresolved"]
    assert row(store, new)["native_attempt"] == {"start_event_id": "evt_5", "start_seq": 5}


def test_streamed_before_relay_eof_tools_terminal_do_not_mean_join_or_step_closed(tmp_path):
    store = ObservationStore(tmp_path)
    w = exchange(store, end=False, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc", "call_id": "call"}))
    for event in (native(w, "step.started", 1), native(w, "tool.input.started", 2, provider_call_id="call"),
                  native(w, "tool.called", 3, provider_call_id="call"), native(w, "tool.success", 4, provider_call_id="call")):
        store.native_fact(event)
    store._reduce()
    assert row(store, w)["provider_phase"] == "open" and row(store, w)["tools"]["phase"] == "settled"
    store.native_fact(native(w, "step.streamed", 5)); store._reduce()
    w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
    drain(store)
    assert row(store, w)["provider_phase"] == "returned" and not row(store, w)["unresolved"]
    assert row(store, w)["step_phase"] == "open"


def test_unresolved_older_than_twelve_hours_restart_gap_and_execution_after_gap(tmp_path):
    clock = [1_700_000_000_000]
    store = ObservationStore(tmp_path, clock=lambda: clock[0])
    w = exchange(store, at=clock[0] - 13 * 3600_000, data=frame("response.completed"))
    clock[0] += 14 * 3600_000
    store._prune(); store._persist()
    assert row(store, w)["unresolved"]
    restarted = ObservationStore(tmp_path, clock=lambda: clock[0])
    restarted._load()
    retained = restarted.snapshot()["streams"][0]
    assert retained["unresolved"] and retained["exchange_id"] == w.base["exchange_id"]
    assert "proxy_restart" in retained["coverage"] and retained["provider_phase"] == "unknown"
    assert retained["as_of_ms"] == w.cell["observed_at_ms"], "restart must retain an actual last-fact clock"
    restarted.native_fact({**native(w, "execution.interrupted", 10), "created": clock[0] + 1})
    restarted._reduce(); restarted._persist()
    assert not restarted.snapshot()["streams"]
    assert json.loads(restarted.persist_path.read_text())["streams"] == []


def test_native_file_partial_line_gap_retirement_and_no_raw_content(tmp_path):
    store = ObservationStore(tmp_path / "proxy")
    w = exchange(store, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc", "call_id": "call"}))
    file = store.native_root / w.base["native_epoch"] / (w.base["plugin_generation"] + ".jsonl")
    file.parent.mkdir(parents=True)
    first = {**native(w, "step.started", 1), "observation_seq": 1, "body": "SENTINEL_SECRET"}
    second = {**native(w, "tool.input.started", 2, provider_call_id="call"), "observation_seq": 3}
    file.write_text(json.dumps(first) + "\n" + json.dumps(second))
    store._tail_native(); store._reduce()
    assert row(store, w)["native_step"] is None
    with file.open("a") as f:
        f.write("\n")
    store._tail_native(); store._reduce()
    assert row(store, w)["native_step"] is None and "native_file_gap" in row(store, w)["coverage"]
    assert "native_binding_coverage_gap" in row(store, w)["coverage"]
    assert row(store, w)["provider_phase"] == "unknown"
    assert "SENTINEL_SECRET" not in json.dumps(store.snapshot())
    store.native_fact({**first, "type": "observation.generation.retired"})
    store._reduce()
    assert "native_generation_retired" in row(store, w)["coverage"]


def test_missing_started_after_file_gap_cannot_borrow_old_reused_attempt_return(tmp_path):
    """T12/T14 real writer/reader interleaving: the missing generation never becomes a latest-step join."""
    store = ObservationStore(tmp_path / "proxy")
    headers = metadata()
    old = exchange(store, headers, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc_old", "call_id": "call_old"}))
    path = store.native_root / old.base["native_epoch"] / (old.base["plugin_generation"] + ".jsonl")
    path.parent.mkdir(parents=True)
    events = [native(old, "step.started", 1), native(old, "tool.input.started", 2, provider_call_id="call_old"),
              native(old, "step.streamed", 3), native(old, "step.ended", 4)]
    path.write_text("".join(json.dumps({**e, "observation_seq": n}) + "\n" for n, e in enumerate(events, 1)))
    store._tail_native(); store._reduce()
    assert not row(store, old)["unresolved"]
    new = exchange(store, {**headers, "x-oc-observe-call-id": str(uuid.uuid4())}, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc_new", "call_id": "call_new"}))
    ready, release, appended = threading.Event(), threading.Event(), threading.Event()
    def writer():
        ready.set()
        assert release.wait(5)
        # observation_seq 5 (the new Step.Started) was lost; seq 6 keeps the reused assistant ID.
        with path.open("a") as f:
            f.write(json.dumps({**native(new, "tool.input.started", 6, provider_call_id="call_new"), "observation_seq": 6}) + "\n")
        appended.set()
    thread = threading.Thread(target=writer)
    thread.start()
    assert ready.wait(5)
    assert row(store, new)["native_step"] is None
    release.set(); assert appended.wait(5); thread.join(5)
    store._tail_native(); store._reduce()
    assert row(store, new)["native_attempt"] is None and row(store, new)["unresolved"]
    assert row(store, new)["provider_phase"] == "unknown"
    assert not row(store, old)["unresolved"], "a gap cannot erase an already witnessed old return"
    store.native_fact(native(new, "execution.succeeded", 7, assistant_message_id=None))
    store._reduce()
    assert not row(store, new)["unresolved"] and row(store, new)["native_attempt"] is None


def test_concurrent_backoffs_same_session_and_same_call_have_exact_attempts(tmp_path):
    store = ObservationStore(tmp_path)
    headers = metadata()
    a = exchange(store, headers, end=False)
    b = exchange(store, headers, end=False)
    a.retry(phase="backoff", attempt=1, next_try_at=9999999999, last_status=429)
    b.retry(phase="backoff", attempt=1, next_try_at=9999999999, last_status=503)
    status = store.snapshot("ses_test")
    assert len(status["sessions"]["ses_test"]["exchange_ids"]) == 2
    a.attempt(2)
    a.retry(phase="recovered", attempt=2, next_try_at=None)
    state = store.snapshot()["sessions"]["ses_test"]
    assert state["exchange_id"] == b.base["exchange_id"] and state["phase"] == "backoff"
    assert len(store.snapshot()["streams"]) == 3


def test_primary_auxiliary_and_shared_affinity_interleave_without_identity_donation(tmp_path):
    """T08: primary is physically held while auxiliary and fork exchanges end on other owner threads."""
    store = ObservationStore(tmp_path)
    headers = {**metadata(), "session-id": "ses_shared_affinity"}
    a_reading, b_ended, release_a = threading.Event(), threading.Event(), threading.Event()
    witnesses = {}
    def primary():
        w = store.open_exchange(headers=headers, session="ses_same", route="openai", model="wire-model",
                                original_body=b"{}", started_at_ms=store.clock(), path="/openai/v1/responses")
        witnesses["primary"] = w
        w.attempt(1); w.response(200, [("content-type", "text/event-stream")])
        w.chunk(frame("response.output_item.added", item={"type":"function_call", "id":"fc_primary", "call_id":"call_primary"}), True)
        a_reading.set()
        assert release_a.wait(5)
        w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
    def auxiliary():
        assert a_reading.wait(5)
        for kind in ("title", "generate", "compaction"):
            h = {**headers, **metadata(kind, epoch=headers["x-oc-observe-native-epoch"], generation=headers["x-oc-observe-plugin-generation"])}
            # Same host session/cache affinity still has a distinct prepared invocation.
            h["session-id"] = headers["session-id"]
            w = store.open_exchange(headers=h, session="ses_same", route="openai", model="wire-model",
                                    original_body=b"{}", started_at_ms=store.clock(), path="/openai/v1/responses")
            witnesses[kind] = w
            w.attempt(1); w.response(200, [("content-type", "text/event-stream")]); w.chunk(frame("response.completed"), True)
            w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
        # A fork and a second exchange of the same prepared call share affinity, never exchange IDs.
        for name, sid in (("fork", "ses_fork"), ("same_call_second_exchange", "ses_same")):
            w = store.open_exchange(headers=headers, session=sid, route="openai", model="wire-model",
                                    original_body=b"{}", started_at_ms=store.clock(), path="/openai/v1/responses")
            witnesses[name] = w
            w.attempt(1); w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
        b_ended.set()
    threads = [threading.Thread(target=primary), threading.Thread(target=auxiliary)]
    for t in threads:
        t.start()
    try:
        assert b_ended.wait(5)
        status = store.snapshot()
        assert row(store, witnesses["primary"])["relay_phase"] == "reading"
        assert row(store, witnesses["primary"])["relay_end_at_ms"] is None
        for kind in ("title", "generate", "compaction"):
            r = row(store, witnesses[kind])
            assert r["relay_phase"] == "normal_end" and not r["unresolved"] and r["native_step"] is None
        assert len({r["exchange_id"] for r in status["streams"]}) == 6
        assert witnesses["primary"].base["call_id"] == witnesses["same_call_second_exchange"].base["call_id"]
        assert len(store.snapshot("ses_same")["streams"]) == 5
    finally:
        release_a.set()
        for t in threads:
            t.join(5)
    assert all(not t.is_alive() for t in threads)
    assert row(store, witnesses["primary"])["unresolved"]


def test_projection_reuses_native_index_until_new_native_facts(tmp_path, monkeypatch):
    store = ObservationStore(tmp_path)
    w = exchange(store, data=frame("response.completed"))
    calls = []
    original = store._native_attempts
    monkeypatch.setattr(store, "_native_attempts", lambda: calls.append(1) or original())
    for _ in range(10):
        store._reduce()
    assert not calls
    store.native_fact(native(w, "step.started", 1))
    store._reduce()
    assert calls == [1]
    store._reduce()
    assert calls == [1]


@pytest.mark.parametrize("end_type", ["succeeded", "failed", "interrupted"])
@pytest.mark.parametrize("restart_before_end", [False, True])
def test_later_execution_end_from_another_epoch_resolves_bound_and_unbound_without_phase_join(tmp_path, end_type, restart_before_end):
    """WO-2: resolution (c) survives native replacement and an old fact's proxy reload."""
    started = 1_700_000_000_000
    clock = lambda: started + 13 * 3600_000
    store = ObservationStore(tmp_path / "proxy", clock=clock)
    headers = metadata()
    bound = exchange(store, headers, at=started, data=frame("response.output_item.added", item={
        "id": "fc_old_epoch", "type": "function_call", "call_id": "call_old_epoch"}))
    unbound = exchange(store, {**headers, "x-oc-observe-call-id": str(uuid.uuid4())}, at=started,
                       data=frame("response.output_text.delta", delta="no-shared-id"))
    for event in (native(bound, "step.started", 1), native(bound, "tool.input.started", 2, provider_call_id="call_old_epoch")):
        store.native_fact(event)
    store._reduce()
    assert row(store, bound)["provider_phase"] == "open" and row(store, unbound)["native_step"] is None
    assert all(r["unresolved"] for r in store.snapshot()["streams"])
    store._persist()
    if restart_before_end:
        store = ObservationStore(tmp_path / "proxy", clock=clock)
        store._load()
    before = {r["exchange_id"]: {k: r[k] for k in ("native_step", "native_attempt", "provider_phase", "step_phase", "tools")}
              for r in store.snapshot()["streams"]}
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    path = store.native_root / epoch / (generation + ".jsonl")
    path.parent.mkdir(parents=True)
    # Older than the existing one-hour GC window, but later than both relay starts.
    # A different-session and equal-created event must not resolve these rows.
    events = [
        {**native(bound, "execution." + end_type, 3), "native_epoch": epoch, "plugin_generation": generation,
         "assistant_message_id": None, "session_id": "ses_other", "created": started + 3},
        {**native(bound, "execution." + end_type, 4), "native_epoch": epoch, "plugin_generation": generation,
         "assistant_message_id": None, "created": started},
    ]
    path.write_text("".join(json.dumps({**e, "observation_seq": n}) + "\n" for n, e in enumerate(events, 1)))
    store._tail_native(); store._reduce()
    assert all(r["unresolved"] for r in store.snapshot()["streams"])
    with path.open("a") as file:
        file.write(json.dumps({**native(bound, "execution." + end_type, 5), "native_epoch": epoch,
                               "plugin_generation": generation, "assistant_message_id": None,
                               "observation_seq": 3, "created": started + 5}) + "\n")
    store._tail_native(); store._reduce()
    after = store.snapshot()["streams"]
    assert not any(r["unresolved"] for r in after)
    if not restart_before_end:
        assert len(after) == 2 and all(r["resolved_by"] == "native_execution_end" for r in after)
        assert {r["exchange_id"]: {k: r[k] for k in before[r["exchange_id"]]} for r in after} == before
    else:
        assert after == [], "retained history is removed, not recertified or rebound to the new epoch"
    # The real worker reduces before GC; an old E2 end cannot disappear before resolving E1.
    store._prune(); store._persist()
    fresh = ObservationStore(tmp_path / "proxy", clock=clock)
    fresh._load()
    assert not fresh.snapshot()["streams"]


@pytest.mark.parametrize("route,path", [("openrouter", "/openrouter/api/v1/chat/completions"),
    ("anthropic", "/v1/messages"), ("google", "/google/v1beta/models/m:streamGenerateContent"),
    ("xai", "/xai/v1/chat/completions"), ("moonshotai", "/moonshotai/v1/chat/completions"),
    ("openai", "/openai/v1/chat/completions")])
def test_outside_responses_route_never_enters_unresolved_even_before_worker_or_after_reload(monkeypatch, tmp_path, route, path):
    """WO-1: the physical status path must know coverage without waiting for parsing."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from oc_stream_status import observation_lines, retry_lines
    now = [1_700_000_000_000]
    store = ObservationStore(tmp_path / "proxy", clock=lambda: now[0])
    w = store.open_exchange(headers={}, session="ses_helper", route=route, model="wire-model",
                            original_body=b"{}", started_at_ms=now[0], path=path)
    w.attempt(1)
    w.retry(phase="backoff", attempt=1, max_retries=10, last_status=429, next_try_at=now[0] / 1000 + 5)
    backing_off = store.snapshot("ses_helper")
    assert backing_off["sessions"]["ses_helper"]["phase"] == "backoff"
    assert retry_lines({**backing_off, "now": now[0] / 1000}, "ses_helper")
    w.response(200, [("content-type", "text/event-stream")])
    w.chunk(frame("response.completed"), True)
    w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
    immediate = store.snapshot("ses_helper")
    fact = immediate["streams"][0]
    assert not fact["unresolved"] and fact["resolved_by"] == "outside_route_coverage"
    assert fact["semantic"]["coverage"] == "pending", "this assertion precedes the off-path worker"
    assert not any("relay ended" in line for line in observation_lines(immediate, "ses_helper"))
    assert immediate["sessions"] == backing_off["sessions"], "outside coverage never changes retry ownership"
    drain(store); store._persist()
    assert not store.parsers and not json.loads(store.persist_path.read_text())["streams"]
    fresh = ObservationStore(tmp_path / "proxy", clock=lambda: now[0]); fresh._load()
    assert not fresh.snapshot()["streams"]
    assert not any("relay ended" in line for line in observation_lines(fresh.snapshot("ses_helper"), "ses_helper"))
    assert w.base["exchange_id"] in store.requests
    now[0] += 3600_001
    store._prune()
    assert not store.transport and w.base["exchange_id"] not in store.requests


@pytest.mark.parametrize("legacy_without_path", [False, True])
def test_load_excludes_known_outside_projection_but_retains_unstamped_openai_responses(tmp_path, legacy_without_path):
    """WO-1: tolerate pre-activation projections without inventing an OpenAI binding."""
    store = ObservationStore(tmp_path / "proxy")
    outside = exchange(store, {}, route="openrouter", path="/openrouter/api/v1/chat/completions")
    wrong_path = exchange(store, {}, route="openai", path="/openai/v1/chat/completions")
    supported = exchange(store, {}, data=frame("response.completed"))
    rows = store.snapshot()["streams"]
    # Reproduce the old persisted mistake explicitly; no fixture relies on new _persist filtering.
    for r in rows:
        r["unresolved"] = True
        if r["exchange_id"] in (outside.base["exchange_id"], wrong_path.base["exchange_id"]):
            r["semantic"] = {"coverage": "outside_route_coverage"}
        if legacy_without_path:
            r.pop("path", None)
    store.persist_path.write_text(json.dumps({"schema": 2, "streams": rows}))
    fresh = ObservationStore(tmp_path / "proxy"); fresh._load()
    kept = fresh.snapshot()["streams"]
    assert len(kept) == 1 and kept[0]["exchange_id"] == supported.base["exchange_id"]
    assert kept[0]["unresolved"] and kept[0]["native_step"] is None and kept[0]["provider_phase"] == "unknown"
    fresh._persist()
    assert len(json.loads(fresh.persist_path.read_text())["streams"]) == 1
