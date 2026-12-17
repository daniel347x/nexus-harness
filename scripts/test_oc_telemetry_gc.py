"""Telemetry's disposable .json.gz cache is gone: reads are stateless engine-decoder reads (Destination 2).

Proves:
- The deleted cache and legacy DB/loader names are absent from oc_telemetry.
- load_steps reads claude_records / agy_records / opencode_records live and creates zero disk cache files,
  with or without use_cache=True (the flag is accepted for compatibility only).
- An unknown engine and a missing transcript_path fail loudly, never silently.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import agy_records
import claude_records
import oc_telemetry as T


DELETED_NAMES = (
    # legacy databases and loaders
    "HOST_DB", "OC_DB", "sqlite3", "open_ro", "oc_rows", "oc_data", "load_opencode",
    "ClaudeParser", "load_claude", "_agy_hook_inventory", "_agy_transcript_identity",
    "_probe_agy_usage_state", "agy_hook_steps", "agy_steps", "_enrich_agy_steps",
    # the .json.gz cache
    "CACHE_DIR", "cache_path", "cache_lock", "cache_get", "cache_put", "cache_version",
    "cache_sources", "cache_source_removed", "cache_sweep",
    # pre-Destination-2 metadata/stamp helpers
    "oc_meta", "oc_stamp", "model_family_known", "agent_model_family", "RECENT_MS",
    "mark_live", "FOLLOWUP_RX", "classify", "learn", "probe", "program_signature",
)


def test_cache_and_legacy_names_are_deleted_from_oc_telemetry():
    for name in DELETED_NAMES:
        assert not hasattr(T, name), f"oc_telemetry still exposes deleted name {name}"


def _claude_transcript(tmp_path: Path) -> Path:
    records = [
        {"type": "user", "uuid": "u1", "timestamp": "2026-10-19T10:00:00Z",
         "message": {"content": "You are a QUICK WORKER (session cc-test) in program [ap:ABCDEF]. "
                                 "Your socket is [ap:SOCKAA]: its note is your prompt."}},
        {"type": "assistant", "uuid": "a1", "timestamp": "2026-10-19T10:00:05Z",
         "message": {"id": "m1", "model": "claude-opus-5-5",
                     "content": [{"type": "text", "text": "done"}],
                     "usage": {"input_tokens": 10, "cache_read_input_tokens": 5,
                               "cache_creation_input_tokens": 0, "output_tokens": 2}}},
    ]
    path = tmp_path / "claude.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def test_load_steps_claude_is_stateless_and_writes_no_cache_files(tmp_path):
    path = _claude_transcript(tmp_path)
    inv = T.Inventory(room=object())
    s = {"sid": "cc-test", "engine": "claude", "transcript_path": str(path)}
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    steps, how = T.load_steps(inv, s)
    assert how == "read" and [st["k"] for st in steps] == ["user", "assistant"]
    assert steps[1]["occ"] == 15
    # use_cache=True is accepted for compatibility, but still performs a live stateless read.
    steps_again, how_again = T.load_steps(inv, s, use_cache=True)
    assert how_again == "read" and steps_again == steps
    after = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert after == before, "load_steps must not create cache files"
    assert not list(tmp_path.rglob("*.gz"))


def _opencode_transport(messages):
    def request(path: str):
        if "/message" in path:
            return 200, {"data": list(messages), "cursor": {}}
        return 404, {"message": f"unknown path {path}"}
    return request


def test_load_steps_opencode_reads_via_injected_transport_statelessly(tmp_path):
    messages = [
        {"id": "m1", "type": "user", "text": "launch", "time": {"created": 1000}},
        {"id": "m2", "type": "assistant", "model": {"providerID": "openai", "id": "gpt-6.1-sol-fast"},
         "tokens": {"input": 5, "output": 1, "reasoning": 0, "cache": {"read": 100, "write": 0}},
         "time": {"created": 2000, "completed": 3000},
         "content": [{"type": "tool", "id": "c1", "name": "read",
                      "state": {"status": "completed", "input": {"filePath": "/repo/a.py"},
                                "content": [{"type": "text", "text": "abc"}]}}]},
    ]
    inv = T.Inventory(room=object(), request=_opencode_transport(messages))
    s = {"sid": "ses_x", "engine": "opencode"}
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    steps, how = T.load_steps(inv, s)
    after = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert after == before
    assert how == "read"
    assert [st["k"] for st in steps] == ["user", "assistant"]
    assert steps[1]["occ"] == 105
    assert steps[1]["calls"][0]["out_len"] == 3


def test_load_steps_antigravity_reads_transcript_statelessly(tmp_path):
    path = tmp_path / "transcript_full.jsonl"
    rows = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\nlaunch prompt\n</USER_REQUEST>", "created_at": "2026-12-12T00:00:00Z"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
         "content": "", "input_tokens": 300, "cache_read_tokens": 700, "output_tokens": 20,
         "created_at": "2026-12-12T00:00:01Z", "model": "gemini-4-neon"},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    inv = T.Inventory(room=object())
    s = {"sid": "agy-6c50ccaa-ed05-4d9c-a81c-c4bb22493693", "engine": "antigravity",
         "transcript_path": str(path), "engine_session_id": "7ab29230-d1b4-43d0-b016-2fd0cc434618"}
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    steps, how = T.load_steps(inv, s)
    after = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert after == before
    assert how == "read"
    assert [st["k"] for st in steps] == ["user", "assistant"]
    assert steps[1]["occ"] == 1000
    assert steps[1]["clock"]["backend"] == "antigravity"


def test_load_steps_fails_loudly_on_unknown_engine_or_missing_copy(tmp_path):
    inv = T.Inventory(room=object())
    with pytest.raises(ValueError, match="unknown session engine"):
        T.load_steps(inv, {"sid": "ses_unknown", "engine": "mystery"})
    with pytest.raises(claude_records.CopyUnavailableError):
        T.load_steps(inv, {"sid": "cc-none", "engine": "claude"})
    with pytest.raises(agy_records.CopyUnavailableError):
        T.load_steps(inv, {"sid": "agy-none", "engine": "antigravity"})
