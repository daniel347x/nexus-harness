"""The sealed stopgap handles only a catalog-confirmed cold model miss; ambiguous generations are never replayed."""
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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
    assert 0 < options["timeout"] <= 123 and len(calls) == 1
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


@pytest.mark.parametrize("code, body", [
    (503, {"message": "unavailable"}),
    (500, {"_tag": "ModelNotFoundError", "providerID": "openai", "modelID": "gpt-6.1-sol"}),
    (502, {"_tag": "ProviderRequestError", "reason": "provider", "message": "generation failed"}),
    (401, {"_tag": "UnauthorizedError", "message": "authentication failed"}),
    (422, {"_tag": "UnsupportedModelError", "message": "unsupported model"}),
    (404, {"_tag": "ProviderRequestError", "reason": "authentication", "message": "provider refused"}),
    (404, {"_tag": "ModelNotFoundError", "providerID": "other", "modelID": "gpt-6.1-sol"}),
    (404, {"_tag": "ModelNotFoundError", "providerID": "openai", "modelID": "another-model"}),
    (404, {"_tag": "ModelNotFoundError", "message": "model identity missing"}),
    (404, {"message": "route not found"}),
    (200, {"text": ""}),
])
def test_stateless_failure_does_not_retry_or_start_a_session(crunch, monkeypatch, code, body):
    calls = []
    monkeypatch.setattr(oc_client, "oc_request",
                        lambda *a, **kw: (calls.append(a) or code, body))
    def forbidden(*a, **kw):
        pytest.fail("A provider or ambiguous failure reached the catalog or a session")
    monkeypatch.setattr(oc_client, "oc_models", forbidden)
    monkeypatch.setattr(note_writer.subprocess, "Popen", forbidden)
    with pytest.raises(note_writer.WriterError, match=f"HTTP {code}") as error:
        note_writer.write("System", "User", "openai/gpt-6.1-sol", "high")
    assert "openai/gpt-6.1-sol#high" in str(error.value)
    assert json.dumps(body) in str(error.value)
    assert len(calls) == 1 and calls[0][1] == "/api/experimental/generate/text"


COLD_ERROR = {"_tag": "ModelNotFoundError", "providerID": "openai", "modelID": "gpt-6.1-sol",
              "message": "Model not found: openai/gpt-6.1-sol"}
MODEL = {"providerID": "openai", "id": "gpt-6.1-sol", "enabled": True}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_cold_model_waits_for_the_base_config_catalog_then_replays_the_same_call(crunch, monkeypatch):
    clock, calls, catalogs, posts = Clock(), [], [], []
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", "/native/base config")
    monkeypatch.setattr(note_writer.time, "sleep", clock.sleep)
    def raw(method, path, body=None, timeout=60):
        assert 0 < timeout <= 10 - clock.now
        calls.append((method, path, timeout))
        clock.now += 0.25
        if method == "GET":
            catalogs.append(parse_qs(urlsplit(path).query))
            assert urlsplit(path).path == "/api/model"
            return 200, {"data": ([MODEL] if len(catalogs) == 2 else [
                MODEL | {"id": "another-model"}, MODEL | {"providerID": "other"}, MODEL | {"enabled": False}])}
        assert method == "POST" and path == "/api/experimental/generate/text"
        posts.append(body)
        return (404, COLD_ERROR) if len(posts) == 1 else (200, {"data": {"text": "Fresh account"}})
    monkeypatch.setattr(oc_client, "oc_raw", raw)
    result = note_writer.write("System", "User", "openai/gpt-6.1-sol", "xhigh", clock=clock, limit=10)
    assert result["text"] == "Fresh account"
    assert result["model"] == "openai/gpt-6.1-sol" and result["effort"] == "xhigh"
    assert posts == [{"model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
                      "prompt": "System\n\n--- User material ---\n\nUser"}] * 2
    assert catalogs == [{"location[directory]": ["/native/base config"]}] * 2
    assert [method for method, _, _ in calls] == ["POST", "GET", "GET", "POST"]
    assert calls[-1][2] < calls[0][2] and result["seconds"] == round(clock.now, 1)


@pytest.mark.parametrize("ready_at_deadline", [False, True])
def test_cold_readiness_keeps_the_typed_error_and_original_budget(crunch, monkeypatch, ready_at_deadline):
    clock, calls = Clock(), []
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", "/native/xdg config")
    monkeypatch.setattr(note_writer.time, "sleep", clock.sleep)
    def raw(method, path, body=None, timeout=60):
        assert 0 < timeout <= 1 - clock.now
        calls.append((method, path, clock.now, timeout))
        if method == "POST":
            clock.now += 0.25
            return 404, COLD_ERROR
        assert parse_qs(urlsplit(path).query) == {"location[directory]": ["/native/xdg config/opencode"]}
        if ready_at_deadline:
            clock.now += timeout
            return 200, {"data": [MODEL]}
        return 200, {"data": []}
    monkeypatch.setattr(oc_client, "oc_raw", raw)
    with pytest.raises(note_writer.WriterError) as error:
        note_writer.write("System", "User", "openai/gpt-6.1-sol", "xhigh", clock=clock, limit=1)
    message = str(error.value)
    assert json.dumps(COLD_ERROR) in message and "openai/gpt-6.1-sol#xhigh" in message
    assert "original 1 s call budget" in message and clock.now == 1
    assert len([row for row in calls if row[0] == "POST"]) == 1
    assert all(at + timeout <= 1 for _, _, at, timeout in calls)


def test_catalog_read_failure_keeps_the_original_typed_model_refusal(crunch, monkeypatch):
    calls = []
    def raw(method, path, body=None, timeout=60):
        calls.append(method)
        return (404, COLD_ERROR) if method == "POST" else (
            503, {"_tag": "ServiceUnavailableError", "message": "Catalog is unavailable"})
    monkeypatch.setattr(oc_client, "oc_raw", raw)
    with pytest.raises(note_writer.WriterError) as error:
        note_writer.write("System", "User", "openai/gpt-6.1-sol", "high")
    message = str(error.value)
    assert json.dumps(COLD_ERROR) in message and "openai/gpt-6.1-sol#high" in message
    assert "ServiceUnavailableError" in message and "Catalog is unavailable" in message
    assert calls == ["POST", "GET"]


@pytest.mark.parametrize("error", [TimeoutError("generation timed out"), OSError("connection was lost")])
def test_generation_transport_failure_is_not_replayed(crunch, monkeypatch, error):
    calls = []
    def request(*args, **kwargs):
        calls.append(args)
        raise error
    monkeypatch.setattr(oc_client, "oc_request", request)
    with pytest.raises(note_writer.WriterError, match="server completion is unknown") as caught:
        note_writer.write("System", "User", "openai/gpt-6.1-sol", "high")
    assert type(error).__name__ in str(caught.value) and "openai/gpt-6.1-sol#high" in str(caught.value)
    assert len(calls) == 1


@pytest.mark.parametrize("second", [(404, COLD_ERROR), TimeoutError("generation timed out"),
                                  (502, {"_tag": "ProviderRequestError", "message": "Provider failed"})])
def test_catalog_confirmed_replay_is_the_only_generation_replay(crunch, monkeypatch, second):
    posts, reads = [], []
    def request(*args, **kwargs):
        posts.append(args)
        if len(posts) == 1:
            return 404, COLD_ERROR
        if isinstance(second, Exception):
            raise second
        return second
    monkeypatch.setattr(oc_client, "oc_request", request)
    monkeypatch.setattr(oc_client, "oc_models", lambda *a, **kw: (reads.append((a, kw)) or [MODEL]))
    with pytest.raises(note_writer.WriterError):
        note_writer.write("System", "User", "openai/gpt-6.1-sol", "high")
    assert len(posts) == 2 and len(reads) == 1
    assert posts[0] == posts[1]


def test_model_catalog_default_call_and_additive_location_timeout(monkeypatch):
    calls = []
    def get(path, timeout=60):
        calls.append((path, timeout))
        return [MODEL]
    monkeypatch.setattr(oc_client, "oc_get", get)
    assert oc_client.oc_models() == [MODEL]
    assert calls == [("/api/model", 60)]
    assert oc_client.oc_models("/base config/é", timeout=2.5) == [MODEL]
    path, timeout = calls[-1]
    assert urlsplit(path).path == "/api/model"
    assert parse_qs(urlsplit(path).query) == {"location[directory]": ["/base config/é"]}
    assert timeout == 2.5
