"""Unit tests for replay_box/models.py: the history rebuilt without thinking, and the canonical request comparison.

Synthetic messages only: no kit, no box, no network.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from replay_box import models  # noqa: E402


def _history():
    return [
        {"id": "m0", "type": "user", "text": "the job", "metadata": {"stamp": {"v": 1}}},
        {"id": "m1", "type": "assistant", "model": {"providerID": "openai", "id": "gpt-6.2-sol-fast", "variant": "max"},
         "native": {"responseId": "resp_1", "serviceTier": "default"}, "tokens": {"input": 5, "reasoning": 3},
         "content": [
             {"type": "reasoning", "text": "**Planning**", "native": {"itemId": "rs_1",
                                                                    "reasoningEncryptedContent": "gAAA"}},
             {"type": "tool", "id": "call_1", "name": "shell", "executed": False,
              "native": {"itemId": "fc_1"}, "state": {"status": "completed", "input": {"command": "ls"},
                                                       "content": [{"type": "text", "text": "a b"}]}},
             {"type": "tool", "id": "call_2", "name": "patch", "executed": False,
              "native": {"itemId": "ctc_2", "custom": True},
              "state": {"status": "completed", "input": {"patchText": "*** Begin Patch"},
                        "content": [{"type": "text", "text": "done"}]}},
         ]},
        {"id": "m2", "type": "synthetic", "text": "<shell id=\"sh_1\">ok</shell>", "metadata": {"source": "shell"}},
    ]


def test_rebuild_removes_reasoning_and_every_native_field():
    original = _history()
    rebuilt, removed = models.rebuild_messages(original)
    assert removed == {"assistant.native": 1, "reasoning parts": 1, "reasoning text characters": 12,
                       "encrypted reasoning items": 1, "tool part native": 2, "custom-tool flags": 1}
    text = json.dumps(rebuilt)
    for gone in ('"native"', "reasoningEncryptedContent", "itemId", "responseId", '"type": "reasoning"',
                 "**Planning**"):
        assert gone not in text
    assert [p["id"] for p in rebuilt[1]["content"]] == ["call_1", "call_2"]
    assert rebuilt[1]["tokens"] == original[1]["tokens"]          # accounting stays; it carries no reasoning text


def test_rebuild_keeps_everything_else_and_leaves_the_input_alone():
    original = _history()
    before = json.dumps(original, sort_keys=True)
    rebuilt, _ = models.rebuild_messages(original)
    assert json.dumps(original, sort_keys=True) == before
    assert rebuilt[0] == original[0] and rebuilt[2] == original[2]
    check = models.check_rebuilt(original, rebuilt)
    assert check["clean"] and check["visible_parts_unchanged"]


def test_check_rebuilt_flags_a_changed_visible_part():
    original = _history()
    rebuilt, _ = models.rebuild_messages(original)
    rebuilt[1]["content"][0]["state"]["input"]["command"] = "ls -la"
    assert not models.check_rebuilt(original, rebuilt)["visible_parts_unchanged"]


def _responses_body(effort="max"):
    return {"model": "gpt-6.2-sol", "reasoning": {"effort": effort}, "tools": [{"type": "function", "name": "shell",
                                                                                "parameters": {"type": "object"}}],
            "input": [{"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "SYS"}]},
                      {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "the job"}]},
                      {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": "{\"command\":\"ls\"}"},
                      {"type": "function_call_output", "call_id": "call_1", "output": "a b"},
                      {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "next"}]},
                      {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "steer"}]}]}


def _messages_body():
    return {"model": "claude-opus-5-5", "system": [{"type": "text", "text": "SYS"}],
            "tools": [{"name": "shell", "input_schema": {"type": "object"}}],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "the job"}]},
                         {"role": "assistant", "content": [{"type": "tool_use", "id": "call_1", "name": "shell",
                                                            "input": {"command": "ls"}}]},
                         {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "a b"},
                                                      {"type": "text", "text": "next"},
                                                      {"type": "text", "text": "steer"}]}]}


def _chat_body():
    return {"model": "deepseek-v4.1-flash", "tools": [{"type": "function", "function": {
        "name": "shell", "parameters": {"type": "object"}}}],
            "messages": [{"role": "system", "content": "SYS"}, {"role": "user", "content": "the job"},
                         {"role": "assistant", "content": "", "tool_calls": [
                             {"id": "call_1", "type": "function",
                              "function": {"name": "shell", "arguments": "{\"command\":\"ls\"}"}}]},
                         {"role": "tool", "tool_call_id": "call_1", "content": "a b"},
                         {"role": "user", "content": "next"}, {"role": "user", "content": "steer"}]}


def test_the_same_history_compares_equal_across_three_wire_formats():
    ref = models.canonical(_responses_body(), "responses")
    for body, fmt in ((_messages_body(), "messages"), (_chat_body(), "chat")):
        c = models.compare(ref, models.canonical(body, fmt))
        assert c["mismatches"] == 0 and c["length_equal"] and c["call_id_differences"] == 0, (fmt, c)
        assert c["system_diff_lines"] == [] and not c["tools_only_in_ref"] and not c["tools_only_in_other"]


def test_a_changed_tool_result_is_a_mismatch():
    ref = models.canonical(_responses_body(), "responses")
    body = _chat_body()
    body["messages"][3]["content"] = "a b c"
    c = models.compare(ref, models.canonical(body, "chat"))
    assert c["mismatches"] == 1 and c["mismatch_rows"][0]["kind"] == "result"


def test_only_the_effort_differs_between_two_gpt_levels():
    a, b = _responses_body("max"), _responses_body("high")
    assert [p for p, _, _ in models._walk(a, b)] == [".reasoning.effort"]


def test_wire_format_by_path():
    assert models.wire_format("/openai/v1/responses") == "responses"
    assert models.wire_format("/v1/messages") == "messages"
    assert models.wire_format("/go/zen/go/v1/chat/completions") == "chat"
