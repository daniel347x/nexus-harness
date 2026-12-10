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


# --- round 2 ------------------------------------------------------------------------------------------------------
def test_every_arm_is_only_a_model_and_every_keyed_route_has_a_host():
    for arm, model in models.MODEL_ARMS.items():
        assert set(model) == {"providerID", "id", "variant"}, arm       # it becomes the session's model verbatim
        assert not model["id"].endswith("-fast"), arm                   # GPT stays on the standard tier
    keyed = {m["providerID"] for m in models.MODEL_ARMS.values()} - {"openai"}
    assert keyed <= set(models.KEYED)
    assert set(models.ARM_NOTES) <= set(models.MODEL_ARMS)


def test_catalog_rate_takes_the_context_tier_a_request_exceeds():
    entry = {"cost": [{"input": 2, "output": 6, "cache": {"read": 0.5, "write": 0}},
                      {"tier": {"type": "context", "size": 200000}, "input": 4, "output": 12, "cache": {"read": 1}}]}
    assert models.catalog_rate(entry, 150_000) == (2, 0.5, 0, 6)
    assert models.catalog_rate(entry, 300_000) == (4, 1, 0, 12)
    assert models.catalog_rate({"cost": []}, 300_000) is None and models.catalog_rate(None, 1) is None


def _run(tmp_path, messages, entry=None):
    class Run:
        out = tmp_path
        name = "r3-test-1"
    (tmp_path / "session-export.json").write_text(json.dumps({"data": {"messages": messages}}))
    if entry:
        (tmp_path / "model-entry.json").write_text(json.dumps(entry))
    return Run()


def test_usage_prices_an_unlisted_model_from_its_own_catalog_entry(tmp_path):
    call = {"type": "assistant", "model": {"providerID": "opencode-go", "id": "grok-4.7", "variant": "xhigh"},
            "tokens": {"input": 1_000_000, "output": 1_000_000, "reasoning": 0, "cache": {"read": 0, "write": 0}}}
    entry = {"providerID": "opencode-go", "id": "grok-4.7",
             "cost": [{"input": 2, "output": 6, "cache": {"read": 0.5}},
                      {"tier": {"type": "context", "size": 200000}, "input": 4, "output": 12, "cache": {"read": 1}}]}
    u = models.usage(_run(tmp_path, [{"type": "user"}] * 54 + [call], entry))
    assert u["calls"] == 1 and u["usd_api"] == 16.0                      # the long tier: 1M × $4 + 1M × $12
    assert u["price_basis"] == {"opencode-go/grok-4.7": "the box catalog's own price (model-entry.json)"}


def test_final_answer_points_at_the_last_assistant_text_after_the_cut(tmp_path):
    msgs = [{"type": "user", "id": f"u{i}"} for i in range(54)] + [
        {"type": "assistant", "id": "msg_a", "content": [{"type": "text", "text": "first"}]},
        {"type": "assistant", "id": "msg_b", "content": [{"type": "text", "text": "the answer"}]},
        {"type": "assistant", "id": "msg_c", "content": [{"type": "tool", "name": "shell"}]},
        {"type": "idle", "id": "msg_d"}]
    fa = models.final_answer(_run(tmp_path, msgs))
    assert fa["final_message_id"] == "msg_b" and fa["final_message_index"] == 55
    assert (tmp_path / "grader/final-message.md").read_text() == "the answer\n"


def test_mounts_parse_mode_fs_and_source_root():
    info = ("36 35 0:31 /__daniel347x/runs/r2-x/home /home/daniel347x rw,nosuid,relatime - 9p drvfs rw\n"
            "40 35 8:32 /usr /usr ro,relatime - ext4 /dev/sdc ro\n")
    assert models._mounts(info) == [
        {"at": "/home/daniel347x", "mode": "rw", "fs": "9p", "root": "/__daniel347x/runs/r2-x/home"},
        {"at": "/usr", "mode": "ro", "fs": "ext4", "root": "/usr"}]


# --- round 3 ------------------------------------------------------------------------------------------------------
def test_round_three_arms_go_through_openrouter_at_a_named_level():
    r3 = {arm: m for arm, m in models.MODEL_ARMS.items() if m["providerID"] == "openrouter"}
    assert len(r3) == 15 and "grok47-max@openrouter" in r3
    assert models.MODEL_ARMS["grok47-max"]["providerID"] == "opencode-go"       # round 2's record still means Go
    assert all(m["variant"] in ("max", "xhigh", "high", "thinking") for m in r3.values())
    assert models.KEYED["openrouter"] == ("openrouter.ai", "authorization")
    assert models.ROUNDS["r3-"].endswith("[ap:MU0691]")
    for level in ("max", "high", "medium"):                                # round 1's Opus route, its level only
        assert models.MODEL_ARMS[f"opus-{level}"] == {**models.MODEL_ARMS["opus-xhigh"], "variant": level}
    assert models.MODEL_ARMS["astra6-high"] == {**models.MODEL_ARMS["astra6-medium"], "variant": "high"}   # Addendum 2


def _sse(*events):
    return ("".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n").encode()


def test_billed_reads_each_call_s_own_usage_report_from_the_recorded_stream(tmp_path):
    req = tmp_path / "requests"
    req.mkdir()
    rows = [{"n": 1, "path": "/openrouter/api/v1/chat/completions"}, {"n": 2, "path": "/openrouter/api/v1/chat/completions"},
            {"n": 3, "path": "/exa/search"}]
    (req / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (req / "0001.response").write_bytes(b": OPENROUTER PROCESSING\n\n" + _sse(
        {"id": "gen-1", "provider": "Google", "choices": [{"delta": {"content": "hi"}}]},
        {"id": "gen-1", "provider": "Google", "choices": [], "usage": {
            "prompt_tokens": 300_000, "completion_tokens": 900, "cost": 0.5,
            "prompt_tokens_details": {"cached_tokens": 280_000},
            "completion_tokens_details": {"reasoning_tokens": 700}}}))
    (req / "0002.response").write_bytes(_sse({"id": "gen-2", "provider": "Google", "usage": {
        "prompt_tokens": 301_000, "completion_tokens": 100, "cost": 0.25}}))
    (req / "0003.response").write_bytes(b'{"results": []}')
    for n, status in ((1, 200), (2, 200)):
        (req / f"000{n}.response.json").write_text(json.dumps(
            {"attempts": [{"status": status, "headers": [["content-type", "text/event-stream"]]}]}))
    b = models.billed(_run(tmp_path, []))
    assert b["usd"] == 0.75 and b["calls_with_usage"] == 2 and b["providers"] == {"Google": 2}
    assert b["tokens"] == {"prompt": 601_000, "cached": 280_000, "cache_write": 0, "completion": 1_000,
                           "reasoning": 700}
    assert b["statuses"] == {"200": 2} and b["first_call"]["n"] == 1
    earlier = tmp_path / "round-2-run"                      # no responses recorded: nothing to report
    earlier.mkdir()
    assert models.billed(_run(earlier, [])) is None


def test_reasoning_kept_copies_the_readable_parts_after_the_cut_in_order(tmp_path):
    msgs = [{"type": "user", "id": f"u{i}", "content": [{"type": "reasoning", "text": "before the cut"}]}
            for i in range(54)] + [
        {"type": "assistant", "id": "msg_a", "content": [{"type": "reasoning", "text": "first thought"},
                                                         {"type": "tool", "name": "shell"}]},
        {"type": "assistant", "id": "msg_b", "content": [{"type": "reasoning", "text": "",
                                                          "native": {"reasoningDetails": [{"type": "reasoning.encrypted"}]}},
                                                         {"type": "reasoning", "text": "second thought"}]}]
    r = models.reasoning_kept(_run(tmp_path, msgs))
    assert (r["parts"], r["readable_parts"], r["without_text"]) == (3, 2, 1)
    text = (tmp_path / "reasoning.md").read_text()
    assert "before the cut" not in text and text.index("first thought") < text.index("second thought")
    assert "## #54 · msg_a · part 0" in text and "## #55 · msg_b · part 1" in text


def test_a_recorded_response_keeps_only_the_attempt_that_reached_opencode(tmp_path):
    from replay_box.proxy_run import RecordedResponse
    calls = []

    class Witness:
        base = {"exchange_id": "e:1"}

        def response(self, status, headers):
            calls.append(("response", status))

        def chunk(self, data, written):
            calls.append(("chunk", data))

        def end(self, phase, **fields):
            calls.append(("end", phase))

    w = RecordedResponse(Witness(), tmp_path / "0007.response")
    w.response(429, [("retry-after", "5")])
    w.chunk(b"never relayed in a real retry", True)
    w.response(200, [("content-type", "text/event-stream"), ("Set-Cookie", "__cf_bm=x")])
    w.chunk(b"data: {}\n\n", True)
    w.end("normal_end", upstream_eof=True, read_error=None)
    assert (tmp_path / "0007.response").read_bytes() == b"data: {}\n\n"
    meta = json.loads((tmp_path / "0007.response.json").read_text())
    assert [a["status"] for a in meta["attempts"]] == [429, 200]
    assert meta["attempts"][1]["headers"] == [["content-type", "text/event-stream"]]
    assert meta["end"] == {"phase": "normal_end", "upstream_eof": True, "read_error": None}
    assert w.base == {"exchange_id": "e:1"} and [c[0] for c in calls] == ["response", "chunk", "response", "chunk",
                                                                           "end"]


# --- round 3's last arm: LongCat 2.5, run after Go's monthly reset (2026-12-10) ------------------------------------
def test_longcat_runs_with_no_level_because_its_route_has_none():
    assert models.MODEL_ARMS["longcat25-max"] == {"providerID": "opencode-go", "id": "longcat-2.5", "variant": None}
    assert models.session_model("longcat25-max") == {"providerID": "opencode-go", "id": "longcat-2.5"}
    assert models.session_model("ds-max") == {"providerID": "opencode-go", "id": "deepseek-v4.1-flash",
                                              "variant": "max"}
    assert models.PRICES[("opencode-go", "longcat-2.5")] == ((0.30, 0.006, 0.0, 1.20), None)


def test_catalog_entry_takes_a_no_variant_arm_and_refuses_a_level_the_route_lacks(tmp_path):
    class Api:
        def __init__(self, model_id, variants):
            self.model_id, self.variants = model_id, variants

        def call(self, method, path, body=None, params=None, timeout=120):
            return 200, {"data": [{"providerID": "opencode-go", "id": self.model_id, "variants": self.variants}]}

    class Run:
        out = tmp_path

    entry = models.catalog_entry(Run(), Api("longcat-2.5", []), "longcat25-max")   # no level to ask for: accepted
    assert entry["variants"] == [] and json.loads((tmp_path / "model-entry.json").read_text())["id"] == "longcat-2.5"
    try:
        models.catalog_entry(Run(), Api("deepseek-v4.1-flash", []), "ds-max")      # a level the route lacks stops it
    except RuntimeError as e:
        assert "offers the levels" in str(e)
    else:
        raise AssertionError("a named level the route does not offer must raise before anything is sent")
