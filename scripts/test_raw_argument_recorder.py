"""Opt-in evidence fixtures; no credentials, real providers or native sessions."""
import gzip
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
from raw_argument_recorder import RawArgumentRecorder
from stream_observation import ObservationStore, ResponseObserver


def cell(**fields):
    return {"session_id": "ses_selected", "exchange_id": "epoch:1", "proxy_attempt": 1,
            "call_id": "prepared-call", "route": "openai", "path": "/openai/v1/responses",
            "model": "openai/gpt-test#xhigh", **fields}


def payloads():
    # Deliberately distinct final arguments; whitespace-only deltas are evidence.
    objects = [
        {"type": "response.created", "response": {"id": "resp_test"}},
        {"type": "response.output_text.delta", "delta": "DO_NOT_RETAIN_NARRATION"},
        {"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc_1", "call_id": "call_one", "name": "record_note", "arguments": ""}},
        {"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc_2", "call_id": "call_two", "name": "record_note", "arguments": ""}},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": '{"note":"old'},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": " "},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_2", "delta": '{"note":"other"}'},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": 'byte\u00a0🙂"}'},
        {"type": "response.function_call_arguments.done", "item_id": "fc_1", "arguments": '{"note":"oldbyte 🙂"}'},
        {"type": "response.output_item.done", "item": {"type": "function_call", "id": "fc_1", "call_id": "call_one", "arguments": '{"note":"oldbyte 🙂"}'}},
        {"type": "response.completed", "response": {"id": "resp_test", "usage": {"input_tokens": 42}}},
    ]
    # Preserve lexical JSON formatting, escaped Unicode and a literal UTF-8 emoji.
    return [json.dumps(obj, ensure_ascii=False, indent=1).replace("old", "\\u006fld") for obj in objects]


def read_rows(root):
    paths = (root / "events.jsonl.1", root / "events.jsonl")
    return [json.loads(line) for path in paths if path.exists() for line in path.read_text().splitlines()]


@pytest.mark.parametrize("encoding", ["identity", "gzip"])
def test_exact_event_data_utf8_split_whitespace_deltas_and_differing_final(tmp_path, capsys, encoding):
    errors = []
    recorder = RawArgumentRecorder({"enabled": True, "sessions": ["ses_selected"], "directory": str(tmp_path)}, tmp_path, lambda: 123, errors.append)
    raw = payloads()
    body = "".join("data: " + text.replace("\n", "\r\ndata: ") + "\r\n\r\n" for text in raw).encode()
    wire = gzip.compress(body) if encoding == "gzip" else body
    parser = ResponseObserver("text/event-stream", encoding, event_sink=recorder.sink(cell()))
    for byte in wire:
        parser.feed(bytes([byte]))
    snapshot = parser.finish()
    recorder.finish(cell(), snapshot, {"assistant_message_id": "msg_exact"})
    rows = read_rows(tmp_path)
    events = rows[:-1]
    assert [r["raw_event"] for r in events] == [raw[i] for i in range(2, 10)]
    for r in events:
        encoded = r["raw_event"].encode()
        assert r["raw_event_bytes"] == len(encoded)
        assert r["raw_event_sha256"] == hashlib.sha256(encoded).hexdigest()
        assert r["session_id"] == "ses_selected" and r["observed_at_ms"] == 123
        assert r["response_id"] == "resp_test"
        assert r["provider_call_id"] == ("call_two" if r["item_id"] == "fc_2" else "call_one")
    parsed = [json.loads(r["raw_event"]) for r in events]
    deltas = "".join(r["delta"] for r in parsed if r["type"].endswith(".delta") and r.get("item_id") == "fc_1")
    done = next(r["arguments"] for r in parsed if r["type"].endswith("arguments.done"))
    assert 'old byte' in deltas and 'oldbyte' in done and deltas != done
    assert rows[-1]["event_type"] == "capture.end" and rows[-1]["native_step"]["assistant_message_id"] == "msg_exact"
    assert "DO_NOT_RETAIN_NARRATION" not in (tmp_path / "events.jsonl").read_text()
    assert not errors and not capsys.readouterr().out and not capsys.readouterr().err


@pytest.mark.parametrize("config,fields", [
    (None, {}), (False, {}), ({"enabled": False}, {}), ({"enabled": True}, {}),
    ({"enabled": True, "sessions": ["ses_other"]}, {}),
    ({"enabled": True, "sessions": ["*"]}, {"model": "claude-test"}),
    ({"enabled": True, "sessions": ["*"]}, {"route": "openrouter"}),
])
def test_off_or_unselected_never_touches_files(tmp_path, config, fields):
    root = tmp_path / "absent"
    recorder = RawArgumentRecorder(config, root, lambda: 0, lambda _: None)
    assert recorder.sink(cell(**fields)) is None
    recorder.finish(cell(**fields), {}, None)
    assert not root.exists()


def test_rotation_total_bound_and_oversized_record_qualified_not_truncated(tmp_path):
    errors = []
    recorder = RawArgumentRecorder({"enabled": True, "sessions": ["*"], "directory": str(tmp_path), "max_bytes": 1100}, tmp_path, lambda: 0, errors.append)
    for n in range(20):
        recorder._write(cell(), event_type="fixture", n=n, text="x" * 400)
    recorder.close()
    files = list(tmp_path.iterdir())
    assert len(files) == 2 and sum(p.stat().st_size for p in files) <= 2200
    assert all(p.stat().st_size <= 1100 for p in files)
    assert read_rows(tmp_path)[-1]["n"] == 19
    before = {p.name: p.read_bytes() for p in files}
    recorder._write(cell(), text="x" * 2000)
    assert errors == ["raw_argument_capture_record_too_large"]
    assert before == {p.name: p.read_bytes() for p in files}
    # Deliberate reconfiguration to a smaller bound doesn't retain oversized old files.
    recorder.max_bytes = 500
    recorder._write(cell(), event_type="small")
    recorder.close()
    assert all(p.stat().st_size <= 500 for p in tmp_path.iterdir())


def test_writer_error_does_not_affect_parser_or_completion(tmp_path, capsys):
    errors = []
    occupied = tmp_path / "not-a-directory"
    occupied.write_text("fixture")
    recorder = RawArgumentRecorder({"enabled": True, "sessions": ["*"], "directory": str(occupied)}, tmp_path, lambda: 0, errors.append)
    parser = ResponseObserver("text/event-stream", event_sink=recorder.sink(cell()))
    for text in payloads():
        parser.feed(("data: " + json.dumps(json.loads(text)) + "\n\n").encode())
    assert parser.finish()["terminal_type"] == "response.completed"
    assert errors and set(errors) == {"raw_argument_capture_writer_error"}
    assert capsys.readouterr().out == ""


def test_token_burst_uses_one_open_not_per_event_metadata_io(tmp_path, monkeypatch):
    recorder = RawArgumentRecorder({"enabled": True, "sessions": ["*"], "directory": str(tmp_path)}, tmp_path, lambda: 0, lambda _: None)
    opened, stats = [], []
    original_open, original_stat = Path.open, Path.stat
    def counted_open(path, *args, **kwargs):
        opened.append(path)
        return original_open(path, *args, **kwargs)
    def counted_stat(path, *args, **kwargs):
        stats.append(path)
        return original_stat(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", counted_open)
    monkeypatch.setattr(Path, "stat", counted_stat)
    for n in range(2000):
        recorder._write(cell(), event_type="response.function_call_arguments.delta", n=n, raw_event='{"delta":" "}')
    recorder.close()
    assert len(opened) == 1 and len(stats) < 10


def test_finite_selected_request_witness_is_exact_and_bounded(tmp_path):
    errors = []
    config = {"enabled": True, "sessions": ["*"], "directory": str(tmp_path), "max_bytes": 4096,
              "requests": {"sessions": ["ses_selected"], "agents": ["conductor"], "max_records": 2}}
    recorder = RawArgumentRecorder(config, tmp_path, lambda: 0, errors.append)
    body = b'{ "instructions": "old byte", "input":[], "reasoning":{"effort":"medium"}}'
    recorder.request(cell(agent="worker"), body)
    recorder.request(cell(agent="conductor", session_id="ses_other"), body)
    assert not list(tmp_path.iterdir())
    for i in range(5):
        recorder.request(cell(agent="conductor", exchange_id=f"epoch:{i}"), body)
    paths = sorted(tmp_path.glob("request-*.json"))
    assert len(paths) == 2
    for path in paths:
        row = json.loads(path.read_text())
        assert row["raw_request"].encode() == body
        assert row["request_sha256"] == hashlib.sha256(body).hexdigest()
        assert row["request_bytes"] == len(body) and path.stat().st_size <= 4096
        assert "headers" not in row
    assert not errors
    recorder = RawArgumentRecorder(config, tmp_path, lambda: 0, errors.append)
    recorder.request(cell(agent="conductor"), b"x" * 5000)
    assert errors == ["raw_argument_capture_request_too_large"]


def test_request_capture_is_separate_opt_in_even_when_arguments_are_selected(tmp_path):
    recorder = RawArgumentRecorder({"enabled": True, "sessions": ["*"]}, tmp_path, lambda: 0, lambda _: None)
    recorder.request(cell(agent="conductor"), b"private original body")
    assert not list(tmp_path.iterdir())


def test_store_uses_existing_parser_and_keeps_capture_out_of_status_and_usage(tmp_path):
    capture = tmp_path / "capture"
    store = ObservationStore(tmp_path / "proxy", raw_arguments={"enabled": True, "sessions": ["*"], "directory": str(capture)})
    w = store.open_exchange(headers={}, session="ses_selected", route="openai", model="gpt-test", original_body=b"{}", started_at_ms=100, path="/openai/v1/responses")
    w.attempt(1)
    w.response(200, [("content-type", "text/event-stream")])
    for text in payloads():
        w.chunk(("data: " + json.dumps(json.loads(text)) + "\n\n").encode(), True)
    w.end("normal_end", upstream_eof=True, terminator_written=True, terminator_flushed=True)
    while not store.jobs.empty():
        store._consume(*store.jobs.get())
    rows = read_rows(capture)
    assert rows[-1]["event_type"] == "capture.end"
    assert rows[-1]["semantic"]["provider_call_ids"] == ["call_one", "call_two"]
    assert rows[-1]["semantic"]["usage"] == {"input_tokens": 42}
    assert "oldbyte" not in json.dumps(store.snapshot())
    usage_files = sorted((tmp_path / "opencode-companion").glob("openai-usage-*.jsonl"))
    assert len(usage_files) == 1
    usage = usage_files[0].read_text()
    assert "oldbyte" not in usage and "raw_event" not in usage
