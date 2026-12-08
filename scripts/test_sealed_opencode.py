"""The approved public stateless stopgap never becomes a tool-enabled session or false usage."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "transcription-pane"))
import note_writer
import claude_crunch
import oc_client
import oc_view
import oc_view_summary
import oc_ask


@pytest.fixture
def crunch(monkeypatch):
    settings = {"sealed_opencode": True, "sealed_models": {
        "standing": "openai/gpt-6.1-sol:xhigh",
        "selector": "openai/gpt-6.1-sol:xhigh",
        "checker": "openai/gpt-6.1-sol:high"}}
    monkeypatch.setattr(claude_crunch, "_read", lambda: settings)
    return settings


def test_public_stateless_call_keeps_explicit_model_no_tools_and_honest_evidence(crunch, monkeypatch):
    calls = []
    def request(method, path, body, **kw):
        calls.append((method, path, body, kw))
        return 200, {"text": "FOR\nAn account.\nTHE STORY SO FAR\nChecked.\nSTATUS\nReady."}
    monkeypatch.setattr(oc_client, "oc_request", request)
    def forbidden(*a, **kw):
        raise AssertionError("Claude account or process path was touched")
    monkeypatch.setattr(note_writer, "capture_selection", forbidden)
    monkeypatch.setattr(note_writer.subprocess, "Popen", forbidden)
    route = note_writer.capture_route(model="openai/gpt-6.1-sol")
    assert oc_view_summary.quota_check(route=route)[0] is None
    got = note_writer.write("Write the account.", "The source material.", "openai/gpt-6.1-sol", "xhigh",
                             route=route, limit=123)
    method, path, body, options = calls[0]
    assert method == "POST" and path == "/api/experimental/generate/text"
    assert body["model"] == {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"}
    assert body["prompt"] == "Write the account.\n\n--- User material ---\n\nThe source material."
    assert options["timeout"] == 123 and len(calls) == 1
    assert got["usage"] == {} and got["account"] is None
    assert got["route"]["usageAvailable"] is False and got["route"]["modelEvidence"] == "requested"
    assert got["route"]["stateless"] and got["route"]["tools"] == got["route"]["mcpServers"] == 0


def test_crunch_choices_and_cli_overrides_use_one_sealed_grammar(crunch, monkeypatch):
    assert oc_view_summary.model_choice() == ("openai/gpt-6.1-sol", "xhigh")
    assert oc_view_summary.combiner_choice() == ("openai/gpt-6.1-sol", "xhigh")
    assert oc_ask.check_choice(None) == ("openai/gpt-6.1-sol", "high")
    assert oc_view._combiner_model("openai/gpt-6.1-sol#high") == "openai/gpt-6.1-sol:high"
    assert oc_view._check_model("openai/gpt-6.1-sol:high") == "openai/gpt-6.1-sol:high"
    monkeypatch.setenv("OC_VIEW_SUMMARY_MODEL", "claude-opus-5-5:high")
    assert oc_view_summary.model_choice() == ("claude-opus-5-5", "high")
    assert oc_view_summary.model_choice("claude-haiku-5-5:low") == ("claude-haiku-5-5", "low")
    monkeypatch.setenv("OC_ASK_CHECK_MODEL", "claude-haiku-5-5:xhigh")
    assert oc_ask.check_choice(None) == ("claude-haiku-5-5", "xhigh")


def test_removing_switch_restores_claude_and_disables_public_stopgap(crunch):
    crunch["sealed_opencode"] = False
    assert oc_view_summary.model_choice() == ("claude-opus-5-5", "high")
    crunch.clear()
    assert oc_view_summary.model_choice() == ("claude-opus-5-5", "high")
    assert oc_view_summary.combiner_choice() == ("claude-opus-5-5", "xhigh")
    assert oc_ask.check_choice(None) == ("claude-haiku-5-5", "xhigh")
    with pytest.raises(note_writer.WriterError, match="model must"):
        note_writer.write("System", "User", "openai/gpt-6.1-sol", "high")


def test_stateless_failure_does_not_retry_or_start_a_session(crunch, monkeypatch):
    calls = []
    monkeypatch.setattr(oc_client, "oc_request",
                        lambda *a, **kw: (calls.append(a) or 503, {"message": "unavailable"}))
    with pytest.raises(note_writer.WriterError, match="HTTP 503"):
        note_writer.write("System", "User", "openai/gpt-6.1-sol", "high")
    assert len(calls) == 1 and calls[0][1] == "/api/experimental/generate/text"
