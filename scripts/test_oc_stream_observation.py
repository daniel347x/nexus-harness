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
from stream_observation import ObservationStore, ResponseObserver, FINGERPRINT, request_facts, request_metadata


def frame(typ, **data):
    return ("data: " + json.dumps({"type": typ, **data}, ensure_ascii=False) + "\n\n").encode()


def metadata(kind="primary", *, epoch=None, generation=None, call=None):
    return {"x-oc-observe-schema": "2", "x-oc-observe-kind": kind,
            "x-oc-observe-native-epoch": epoch or str(uuid.uuid4()),
            "x-oc-observe-plugin-generation": generation or str(uuid.uuid4()),
            "x-oc-observe-call-id": call or str(uuid.uuid4()), "x-oc-observe-agent": "test",
             "x-oc-observe-model": "openai/gpt-test#xhigh", "x-oc-observe-native-state": "observing"}


@pytest.mark.parametrize('headers,status', [
    ({}, 'missing'),
    ({'x-oc-observe-kind': 'primary'}, 'invalid'),
    ({'x-oc-observe-schema': 'wrong', 'x-oc-observe-kind': 'primary'}, 'invalid'),
])
def test_missing_or_invalid_metadata_does_not_guess_primary(headers, status):
    result = request_metadata(headers)
    assert result['request_metadata'] == status
    assert all(result[field] is None for field in ('kind', 'call_id', 'agent', 'model'))


@pytest.mark.parametrize('kind', ['primary', 'title', 'generate', 'compaction'])
def test_complete_metadata_preserves_the_actual_kind(kind):
    headers = metadata(kind)
    result = request_metadata(headers)
    assert result['request_metadata'] == 'complete' and result['kind'] == kind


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


def _supervise(state_dir, *stores, invocation="test-invocation"):
    state_dir.mkdir(parents=True, exist_ok=True)
    workers = []
    for store in stores:
        writer = store._writer()
        workers.append({"epoch": store.epoch, "state": writer.get("state"), "commit": None,
                        "started_for": None, "witness": writer.get("witness")})
    payload = {"schema": 1, "invocation_id": invocation, "reload_seq": 0, "last_reload": None,
               "reloads": {}, "workers": workers}
    (state_dir / "supervisor.json").write_text(json.dumps(payload), encoding="utf-8")


def _peer_store(state_dir, *, clock=None, native_root=None, invocation="test-invocation"):
    return ObservationStore(state_dir, native_root=native_root, clock=clock,
                            current_invocation_id=invocation, process_reader=lambda *a, **k: "alive")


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
    _supervise(tmp_path, store)
    restarted = _peer_store(tmp_path, clock=lambda: clock[0])
    restarted._load()
    retained = restarted.snapshot()["streams"][0]
    assert retained["unresolved"] and retained["exchange_id"] == w.base["exchange_id"]
    assert "proxy_other_epoch" in retained["coverage"] and retained["provider_phase"] == "unknown"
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
    """WO-1: a live peer epoch's outside-route projection stays out while an unstamped OpenAI response is retained."""
    peer = ObservationStore(tmp_path / "proxy")
    peer.health = {**peer.health, "worker_state": "observing"}
    outside = exchange(peer, {}, route="openrouter", path="/openrouter/api/v1/chat/completions")
    wrong_path = exchange(peer, {}, route="openai", path="/openai/v1/chat/completions")
    supported = exchange(peer, {}, data=frame("response.completed"))
    rows = peer.snapshot()["streams"]
    for r in rows:
        r["unresolved"] = True
        if r["exchange_id"] in (outside.base["exchange_id"], wrong_path.base["exchange_id"]):
            r["semantic"] = {"coverage": "outside_route_coverage"}
        if legacy_without_path:
            r.pop("path", None)
    state_dir = tmp_path / "proxy"
    epoch_dir = state_dir / "stream-epochs"
    epoch_dir.mkdir(parents=True, exist_ok=True)
    snapshot = {"schema": 2, "persistence": 3, "source": "proxy", "proxy_epoch": peer.epoch,
                "created_at": peer.created_at, "writer": peer._writer(), "final": False,
                "streams": rows, "resolutions": [], "acknowledgements": [],
                "native_checkpoint": {"version": 3, "root": str(peer.native_root), "files": [],
                                      "events": [], "needs": [], "generations": []}}
    (epoch_dir / f"{peer.epoch}.json").write_text(json.dumps(snapshot), encoding="utf-8")
    _supervise(state_dir, peer)
    fresh = _peer_store(state_dir); fresh._load()
    kept = fresh.snapshot()["streams"]
    assert len(kept) == 1 and kept[0]["exchange_id"] == supported.base["exchange_id"]
    assert kept[0]["unresolved"] and kept[0]["native_step"] is None and kept[0]["provider_phase"] == "unknown"
    fresh._persist()
    assert json.loads(fresh.persist_path.read_text())["streams"] == [], "a new epoch must not re-own the old unresolved row"
    again = _peer_store(state_dir); again._load()
    assert len(again.snapshot()["streams"]) == 1 and again.snapshot()["streams"][0]["exchange_id"] == supported.base["exchange_id"]

def native_file(store, epoch, generation, facts, *, append=False):
    """Write only synthetic whitelisted native facts; returns the exact appended entity bytes."""
    path = store.native_root / epoch / (generation + ".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = b"".join((json.dumps({"schema": 2, "source": "native", "native_epoch": epoch,
        "plugin_generation": generation, **fact}) + "\n").encode() for fact in facts)
    with path.open("ab" if append else "wb") as file:
        file.write(payload)
    return path, payload


def count_native_reads(monkeypatch, root):
    """Count actual native bytes opened/read, not elapsed time or a mocked cursor decision."""
    opened, chunks = [], []
    original = Path.open
    class Counted:
        def __init__(self, path, file): self.path, self.file = path, file
        def __enter__(self): return self
        def __exit__(self, *args): return self.file.__exit__(*args)
        def readline(self, *args):
            data = self.file.readline(*args); chunks.append((self.path, len(data))); return data
        def __getattr__(self, name): return getattr(self.file, name)
    def open_file(path, *args, **kwargs):
        file = original(path, *args, **kwargs)
        if path.is_relative_to(root) and args and args[0] == "rb":
            opened.append(path); return Counted(path, file)
        return file
    monkeypatch.setattr(Path, "open", open_file)
    return opened, chunks


def test_native_checkpoint_reads_only_appended_or_new_bytes_and_matches_full_read(monkeypatch, tmp_path):
    """WO-3: all epochs resume, including old-process appends and cross-epoch (c)."""
    now = 1_800_000_000_000
    store = ObservationStore(tmp_path / "proxy", clock=lambda: now)
    target = exchange(store, at=now - 30 * 24 * 3600_000, data=frame("response.completed"))
    still_open = exchange(store, session="ses_still_open", data=frame("response.output_item.added", item={
        "id": "fc_retained", "type": "function_call", "call_id": "call_retained"}))
    epochs = [(str(uuid.uuid4()), str(uuid.uuid4())) for _ in range(4)]
    files = []
    for epoch, generation in epochs:
        facts = [{"type": "session.execution.succeeded", "event_id": f"evt_{epoch}_{n}", "observation_seq": n,
                  "session_id": f"ses_history_{n}", "created": now - 2 * 24 * 3600_000 + n,
                  "observed_at_ms": now - 2 * 24 * 3600_000 + n} for n in range(1, 1001)]
        files.append(native_file(store, epoch, generation, facts)[0])
    retained_events = [{**native(still_open, "step.started", 1), "observation_seq": 1},
                       {**native(still_open, "tool.input.started", 2, provider_call_id="call_retained"), "observation_seq": 2}]
    bound_file, _ = native_file(store, still_open.base["native_epoch"], still_open.base["plugin_generation"], retained_events)
    store._tail_native(); store._reduce(); store._persist()
    assert row(store, still_open)["native_step"] and row(store, target)["unresolved"]
    original_bytes = {p: p.read_bytes() for p in files + [bound_file]}
    # Append to an old epoch (not just the newest) and create another new file.
    path, append = native_file(store, *epochs[0], [{"type": "session.execution.succeeded", "event_id": "evt_cross_epoch",
        "observation_seq": 1001, "session_id": "ses_test", "created": now, "observed_at_ms": now}], append=True)
    new_epoch, new_generation = str(uuid.uuid4()), str(uuid.uuid4())
    new_file, new_bytes = native_file(store, new_epoch, new_generation, [{"type": "observation.generation.started",
        "observation_seq": 1, "observed_at_ms": now}])
    full = ObservationStore(tmp_path / "full", native_root=store.native_root, clock=lambda: now)
    # A full-read control starts with the same retained projection, no cursors.
    projection = json.loads(store.persist_path.read_text()); projection.pop("native_checkpoint", None)
    full.state_dir.mkdir(); full.legacy_path.write_text(json.dumps(projection))
    full._load(); full._tail_native(); full._reduce()
    opened, reads = count_native_reads(monkeypatch, store.native_root)
    resumed = ObservationStore(tmp_path / "proxy", clock=lambda: now)
    resumed._load(); resumed._tail_native(); resumed._reduce()
    assert set(opened) == {path, new_file} and sum(n for _, n in reads) == len(append) + len(new_bytes)
    assert not any(c.startswith("native_file_") or c in ("native_reader_error", "native_binding_coverage_gap") for c in resumed.health["coverage"])
    assert resumed.snapshot()["streams"] == full.snapshot()["streams"]
    assert all(r["exchange_id"] != target.base["exchange_id"] for r in resumed.snapshot()["streams"])
    assert not resumed.snapshot()["streams"], "an old epoch's retained row is not re-owned by a new epoch"
    # No history file was mutated; the only changed file contains exactly its explicit test append.
    assert all(p.read_bytes() == (raw + append if p == path else raw) for p, raw in original_bytes.items())
    opened.clear(); reads.clear()
    # Later writes to an already skipped epoch are still consumed, without restarting.
    _, later = native_file(store, still_open.base["native_epoch"], still_open.base["plugin_generation"],
        [{**native(still_open, "step.streamed", 3), "observation_seq": 3}], append=True)
    resumed._tail_native(); resumed._reduce(); resumed._persist()
    assert opened == [bound_file] and sum(n for _, n in reads) == len(later)
    assert not resumed.snapshot()["streams"] and resumed.health["coverage"] == []


@pytest.mark.parametrize("rewrite", ["replace", "truncate", "same_size"])
def test_native_checkpoint_keeps_replacement_and_sequence_witnesses(monkeypatch, tmp_path, rewrite):
    store = ObservationStore(tmp_path / "proxy")
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    path, payload = native_file(store, epoch, generation, [{"type": "observation.generation.started", "observation_seq": 1}])
    store._tail_native(); store._reduce(); store._persist()
    resumed = ObservationStore(tmp_path / "proxy"); resumed._load()
    opened, reads = count_native_reads(monkeypatch, store.native_root)
    resumed._tail_native()
    assert opened == [] and reads == [], "persisted EOF does not reopen already-reduced native data"
    if rewrite == "replace":
        replacement = path.with_suffix(".replacement")
        replacement.write_bytes(payload); replacement.replace(path)
    elif rewrite == "truncate":
        path.write_bytes(b"")
    else:
        # Same inode and byte size, but positively modified contents/mtime.
        before = path.stat()
        path.write_bytes(payload.replace(b'"observation_seq": 1', b'"observation_seq": 9'))
        import os
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
    resumed._tail_native(); resumed._reduce()
    assert resumed.health["coverage"] == [], "a source replacement is not a global observer failure"
    if rewrite == "same_size":
        # Current kept contract: geometry witnesses only (st_dev, st_ino) and byte offset, no mtime checks.
        assert resumed.native_files[path]["coverage"] == []
    else:
        assert "native_file_replaced" in resumed.native_files[path]["coverage"]
        if rewrite == "truncate":
            assert "native_file_gap" not in resumed.native_files[path]["coverage"]


@pytest.mark.parametrize("rewrite", ["replace", "same_size"])
def test_current_file_witness_avoids_replaying_obsolete_snapshot_versions(monkeypatch, tmp_path, rewrite):
    """A known replacement is reread once, not once per surviving old authority."""
    store = ObservationStore(tmp_path / "proxy")
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    path, payload = native_file(store, epoch, generation, [{"type": "observation.generation.started", "observation_seq": 1}])
    store._tail_native(); store._persist()
    if rewrite == "replace":
        replacement = path.with_suffix(".replacement")
        replacement.write_bytes(payload); replacement.replace(path)
    else:
        before = path.stat()
        path.write_bytes(payload.replace(b'"observation_seq": 1', b'"observation_seq": 9'))
        import os
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
    current = ObservationStore(store.state_dir); current._load(); current._tail_native(); current._persist()
    if rewrite == "replace":
        assert "native_file_replaced" in current.native_files[path]["coverage"]
    else:
        # Current kept contract: a same-inode same-size change is not a positive geometry replacement witness.
        assert current.native_files[path]["coverage"] == []
    opened, reads = count_native_reads(monkeypatch, store.native_root)
    fresh = ObservationStore(store.state_dir); fresh._load(); fresh._tail_native(); fresh._reduce()
    assert fresh.native_files[path]["offset"] == path.stat().st_size and not opened and not reads
    if rewrite == "replace":
        assert fresh.native_generations[(epoch, generation)]["evidence_gap"] is True, "cache recovery is not evidence healing"
    else:
        assert not fresh.native_generations.get((epoch, generation), {}).get("evidence_gap", False)
    assert fresh.health["coverage"] == []


def test_checkpoint_preserves_inflight_native_attempt_even_before_exchange_arrives(monkeypatch, tmp_path):
    store = ObservationStore(tmp_path / "proxy")
    headers = metadata()
    # Step.Started can precede proxy acceptance of its prepared invocation.
    fake = type("Witness", (), {"base": {"native_epoch": headers["x-oc-observe-native-epoch"],
        "plugin_generation": headers["x-oc-observe-plugin-generation"], "session_id": "ses_test", "started_at_ms": store.clock()}})()
    path, _ = native_file(store, fake.base["native_epoch"], fake.base["plugin_generation"],
        [{**native(fake, "step.started", 1), "observation_seq": 1},
         {**native(fake, "tool.input.started", 2, provider_call_id="call_inflight"), "observation_seq": 2}])
    store._tail_native(); store._reduce(); store._persist()
    opened, reads = count_native_reads(monkeypatch, store.native_root)
    resumed = ObservationStore(tmp_path / "proxy"); resumed._load(); resumed._tail_native(); resumed._reduce()
    assert not opened and not reads
    w = exchange(resumed, headers, data=frame("response.output_item.added", item={
        "id": "fc_inflight", "type": "function_call", "call_id": "call_inflight"}))
    assert row(resumed, w)["native_attempt"] == {"start_event_id": "evt_1", "start_seq": 1}
    assert row(resumed, w)["provider_phase"] == "open" and resumed.health["coverage"] == []


def test_native_checkpoint_partial_line_and_failed_atomic_write_resume_from_last_commit(monkeypatch, tmp_path):
    store = ObservationStore(tmp_path / "proxy")
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    path, first = native_file(store, epoch, generation, [{"type": "observation.generation.started", "observation_seq": 1}])
    _, second = native_file(store, epoch, generation, [{"type": "observation.generation.retired", "observation_seq": 2}], append=True)
    path.write_bytes(first + second[:-1])
    store._tail_native(); store._reduce(); store._persist()
    with path.open("ab") as file: file.write(b"\n")
    persisted = store.persist_path.read_bytes()
    store._tail_native(); store._reduce()
    original_replace = Path.replace
    def fail_checkpoint(path, target):
        if path.parent == store.persist_path.parent and path.name.endswith(".tmp"):
            raise OSError("injected atomic checkpoint failure")
        return original_replace(path, target)
    monkeypatch.setattr(Path, "replace", fail_checkpoint)
    store._persist()
    assert store.persist_path.read_bytes() == persisted and "persistence_writer_error" in store.health["coverage"]
    opened, reads = count_native_reads(monkeypatch, store.native_root)
    resumed = ObservationStore(tmp_path / "proxy"); resumed._load(); resumed._tail_native(); resumed._reduce()
    assert opened == [path] and sum(n for _, n in reads) == len(second)
    assert resumed.native_generations[(epoch, generation)]["state"] == "retired"
    assert not any(c.startswith("native_file_") for c in resumed.health["coverage"])


@pytest.mark.parametrize("prior_failure", ["removed_while_down", "removed_while_running", "reader_error", "replaced"])
def test_restart_drops_prior_io_qualifications_and_missing_cursors_across_two_restarts(monkeypatch, tmp_path, prior_failure):
    """WO-R2-1: restart recovery equals full read, for new and retained exact native attempts."""
    import shutil
    from oc_stream_status import observation_lines
    now = 1_800_000_000_000
    state, root = tmp_path / "proxy", tmp_path / "native"
    old_epoch, old_gen, epoch, generation = (str(uuid.uuid4()) for _ in range(4))
    store = ObservationStore(state, native_root=root, clock=lambda: now)
    old_file, old_bytes = native_file(store, old_epoch, old_gen, [
        {"type": "observation.generation.started", "observation_seq": 1},
        {"type": "observation.generation.retired", "observation_seq": 2}])
    headers = metadata(epoch=epoch, generation=generation)
    retained = exchange(store, headers, session="ses_retained", data=frame("response.output_item.added", item={
        "id": "fc_retained_r2", "type": "function_call", "call_id": "call_retained_r2"}))
    current_file, _ = native_file(store, epoch, generation, [
        {"type": "observation.generation.started", "observation_seq": 1},
        {**native(retained, "step.started", 1), "observation_seq": 2},
        {**native(retained, "tool.input.started", 2, provider_call_id="call_retained_r2"), "observation_seq": 3}])
    store._tail_native(); store._reduce(); store._persist()
    assert row(store, retained)["native_step"] and row(store, retained)["unresolved"]
    seq = 4
    old_code = None
    if prior_failure.startswith("removed"):
        shutil.rmtree(old_file.parent)  # only this test's finished native epoch
        if prior_failure == "removed_while_running":
            store._tail_native(); store._reduce()
            old_code = "native_file_missing"
    elif prior_failure == "replaced":
        replacement = old_file.with_suffix(".replacement")
        replacement.write_bytes(old_bytes); replacement.replace(old_file)
        store._tail_native(); store._reduce()
        old_code = "native_file_replaced"
    else:
        native_file(store, epoch, generation, [{"type": "observation.generation.started", "observation_seq": seq}], append=True)
        seq += 1
        original = Path.open
        def fail_read(path, *args, **kwargs):
            if path == current_file and args and args[0] == "rb": raise PermissionError("injected transient native read")
            return original(path, *args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", fail_read)
            store._tail_native()
        store._tail_native(); store._reduce()
        old_code = "native_reader_error"
    if old_code:
        assert old_code not in store.health["coverage"], "OS-06/17 replace global, in-store stickiness with source scope"
        if prior_failure == "removed_while_running":
            assert old_file not in store.native_files and store.native_generations[(old_epoch, old_gen)]["evidence_gap"]
        elif prior_failure == "reader_error":
            assert old_code not in store.native_files[current_file]["coverage"], "the successful retry consumed every byte"
        elif prior_failure == "replaced":
            assert old_code in store.native_files[old_file]["coverage"]
    store._persist()
    saved = json.loads(store.persist_path.read_text())
    # Load even a checkpoint produced by the earlier implementation, not only new writes.
    if old_code:
        saved["native_checkpoint"]["version"] = 1
        saved["native_checkpoint"]["coverage"] = [old_code]
        store.persist_path.write_text(json.dumps(saved))
    native_file(store, epoch, generation, [{**native(retained, "step.streamed", 3), "observation_seq": seq}], append=True)
    seq += 1
    resumed = ObservationStore(state, native_root=root, clock=lambda: now)
    resumed._load(); resumed._tail_native(); resumed._reduce()
    assert not any(c in resumed.health["coverage"] for c in ("native_file_missing", "native_file_replaced", "native_reader_error"))
    assert not resumed.snapshot()["streams"], "retained bound attempt resolves on its own later Streamed"
    if prior_failure.startswith("removed"):
        assert old_file not in resumed.native_files
    # A projection-only full-read control uses the same exact native facts.
    full = ObservationStore(tmp_path / "full", native_root=root, clock=lambda: now)
    projection = json.loads(store.persist_path.read_text()); projection.pop("native_checkpoint")
    full.state_dir.mkdir(); full.legacy_path.write_text(json.dumps(projection))
    full._load(); full._tail_native(); full._reduce()
    assert full.snapshot()["streams"] == resumed.snapshot()["streams"]
    for round_number, active in enumerate((resumed, None), 1):
        if active is None:
            active = ObservationStore(state, native_root=root, clock=lambda: now)
            active._load(); active._tail_native(); active._reduce()
        w = exchange(active, metadata(epoch=epoch, generation=generation), session="ses_fresh", data=frame(
            "response.output_item.added", item={"id": f"fc_fresh_{round_number}", "type": "function_call", "call_id": f"call_fresh_{round_number}"}))
        facts = [native(w, "step.started", 1, mid=f"msg_fresh_{round_number}", event_id=f"evt_fresh_start_{round_number}"),
                 native(w, "tool.input.started", 2, mid=f"msg_fresh_{round_number}", event_id=f"evt_fresh_tool_{round_number}", provider_call_id=f"call_fresh_{round_number}"),
                 native(w, "step.streamed", 3, mid=f"msg_fresh_{round_number}", event_id=f"evt_fresh_return_{round_number}")]
        native_file(store, epoch, generation, [{**f, "observation_seq": seq + n} for n, f in enumerate(facts)], append=True)
        seq += len(facts)
        active._tail_native(); active._reduce()
        fact = row(active, w)
        assert fact["native_step"]["assistant_message_id"] == f"msg_fresh_{round_number}"
        assert fact["native_attempt"]["start_event_id"] == f"evt_fresh_start_{round_number}"
        assert fact["resolved_by"] == "native_provider_return" and not fact["unresolved"]
        assert not any(line.startswith("relay ended") for line in observation_lines(active.snapshot("ses_fresh"), "ses_fresh"))
        assert not any(c.startswith("native_file_") or c == "native_reader_error" for c in active.health["coverage"])
        active._persist()
        checkpoint = json.loads(active.persist_path.read_text())["native_checkpoint"]
        if prior_failure.startswith("removed"):
            assert not any(old_epoch in cursor["path"] for cursor in checkpoint["files"])


@pytest.mark.parametrize("code", ["native_file_gap", "native_file_invalid"])
def test_checkpoint_recovers_legacy_global_byte_codes_as_file_scoped_evidence(monkeypatch, tmp_path, code):
    """OS-17: legacy global codes require one full read, not indefinite global poisoning."""
    store = ObservationStore(tmp_path / "proxy")
    epoch, generation, healthy_gen = (str(uuid.uuid4()) for _ in range(3))
    path, _ = native_file(store, epoch, generation, [{"type": "observation.generation.started", "observation_seq": 1}])
    with path.open("ab") as file:
        file.write(b'{invalid\n' if code.endswith("invalid") else (json.dumps({"schema": 2, "native_epoch": epoch,
            "plugin_generation": generation, "type": "observation.generation.started", "observation_seq": 3}) + "\n").encode())
    healthy, _ = native_file(store, epoch, healthy_gen, [{"type": "observation.generation.started", "observation_seq": 1}])
    store._tail_native(); store._persist()
    data = json.loads(store.persist_path.read_text())
    data["native_checkpoint"]["version"] = 1
    data["native_checkpoint"]["coverage"] = [code, "native_reader_error"]
    for cursor in data["native_checkpoint"]["files"]:
        cursor.pop("coverage", None)
    store.persist_path.write_text(json.dumps(data))
    opened, reads = count_native_reads(monkeypatch, store.native_root)
    fresh = ObservationStore(tmp_path / "proxy"); fresh._load(); fresh._tail_native(); fresh._persist()
    assert set(opened) == {path, healthy} and sum(n for _, n in reads) == path.stat().st_size + healthy.stat().st_size
    assert fresh.health["coverage"] == [] and fresh.native_files[path]["coverage"] == [code]
    assert fresh.native_files[healthy]["coverage"] == []
    checkpoint = json.loads(fresh.persist_path.read_text())["native_checkpoint"]
    assert checkpoint["version"] == 3 and "coverage" not in checkpoint
    opened.clear(); reads.clear()
    again = ObservationStore(tmp_path / "proxy"); again._load(); again._tail_native()
    assert not opened and not reads and again.native_files[path]["coverage"] == [code]


@pytest.mark.parametrize("anomaly", ["gap", "invalid", "missing", "read_error", "replace"])
@pytest.mark.parametrize("same_epoch", [False, True])
def test_file_anomaly_qualifies_its_evidence_without_blinding_new_work(monkeypatch, tmp_path, anomaly, same_epoch):
    store = ObservationStore(tmp_path / "proxy")
    old = exchange(store, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc_old", "call_id": "call_old"}))
    path, payload = native_file(store, old.base["native_epoch"], old.base["plugin_generation"], [
        {**native(old, "step.started", 1), "observation_seq": 1},
        {**native(old, "tool.input.started", 2, provider_call_id="call_old"), "observation_seq": 2}])
    store._tail_native(); store._reduce()
    assert row(store, old)["native_step"] and row(store, old)["provider_phase"] == "open"
    healthy = exchange(store, metadata(epoch=old.base["native_epoch"] if same_epoch else None), session="ses_new",
        data=frame("response.completed", response={"id": "resp_new"}))
    healthy_path, _ = native_file(store, healthy.base["native_epoch"], healthy.base["plugin_generation"], [
        {**native(healthy, "step.started", 1, mid="msg_new", event_id="evt_new_start"), "observation_seq": 1},
        {**native(healthy, "step.ended", 2, mid="msg_new", event_id="evt_new_end", response_id="resp_new"), "observation_seq": 2}])
    if anomaly == "missing":
        path.unlink()
    elif anomaly == "replace":
        replacement = path.with_suffix(".replacement")
        replacement.write_bytes(payload); replacement.replace(path)
    else:
        with path.open("ab") as file:
            file.write(b'not-json\n' if anomaly == "invalid" else (json.dumps({**native(old, "step.streamed", 3),
                "observation_seq": 4 if anomaly == "gap" else 3}) + "\n").encode())
    original = Path.open
    def fail_old(path_, *args, **kwargs):
        if anomaly == "read_error" and path_ == path and args and args[0] == "rb":
            raise PermissionError("injected unreadable old source")
        return original(path_, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_old)
        store._tail_native(); store._reduce()
    bad = row(store, old)
    code = {"gap": "native_file_gap", "invalid": "native_file_invalid", "missing": "native_evidence_unavailable",
            "read_error": "native_reader_error", "replace": "native_file_replaced"}[anomaly]
    good = row(store, healthy)
    assert good["native_step"]["assistant_message_id"] == "msg_new" and good["resolved_by"] == "native_provider_return"
    assert not good["unresolved"] and good["provider_phase"] == "returned" and good["coverage"] == []
    assert bad["unresolved"] and bad["provider_phase"] == "unknown" and code in bad["coverage"]
    assert "native_binding_coverage_gap" in bad["coverage"]
    assert store.health["coverage"] == [] and store.native_files[healthy_path]["coverage"] == []
    if anomaly == "read_error":
        store._tail_native(); store._reduce()
        assert not row(store, old)["unresolved"] and "native_reader_error" not in row(store, old)["coverage"]


@pytest.mark.parametrize("code", ["native_file_gap", "native_file_invalid"])
@pytest.mark.parametrize("remove_while_running", [False, True])
def test_vanished_file_codes_clear_without_healing_affected_retained_facts(tmp_path, code, remove_while_running):
    store = ObservationStore(tmp_path / "proxy")
    old = exchange(store, data=frame("response.output_item.added", item={"type": "function_call", "id": "fc", "call_id": "call"}))
    path, _ = native_file(store, old.base["native_epoch"], old.base["plugin_generation"], [
        {**native(old, "step.started", 1), "observation_seq": 1},
        {**native(old, "tool.input.started", 2, provider_call_id="call"), "observation_seq": 2}])
    store._tail_native(); store._reduce()
    with path.open("ab") as file:
        file.write(b'invalid\n' if code.endswith("invalid") else (json.dumps({**native(old, "step.streamed", 3), "observation_seq": 4}) + "\n").encode())
    store._tail_native(); store._reduce(); store._persist()
    _supervise(tmp_path / "proxy", store)
    before = _peer_store(tmp_path / "proxy"); before._load(); before._tail_native(); before._reduce()
    assert before.snapshot()["streams"][0]["unresolved"]
    path.unlink()
    if remove_while_running:
        before._tail_native(); before._reduce(); before._persist()
    after = _peer_store(tmp_path / "proxy"); after._load(); after._tail_native(); after._reduce(); after._persist()
    assert after.health["coverage"] == [], "a vanished file's byte-derived code must not cross another restart globally"
    affected = after.snapshot()["streams"][0]
    assert affected["unresolved"] and affected["provider_phase"] == "unknown" and code in affected["coverage"]
    assert "native_evidence_unavailable" in affected["coverage"] and path not in after.native_files
    saved = json.loads(after.persist_path.read_text())
    assert not saved["native_checkpoint"]["files"] and "coverage" not in saved["native_checkpoint"]
    fresh = exchange(after, session="ses_new", data=frame("response.completed", response={"id": "resp_new"}))
    for event in (native(fresh, "step.started", 1, event_id="evt_fresh_start"),
                  native(fresh, "step.ended", 2, event_id="evt_fresh_end", response_id="resp_new")):
        after.native_fact(event)
    after._reduce()
    assert not row(after, fresh)["unresolved"] and row(after, fresh)["coverage"] == []
