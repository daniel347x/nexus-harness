"""The title-bar counters run only their existing read-only censuses, with no deadline or cache."""
import scratch_settings  # noqa: F401
import http.client
import json
from pathlib import Path
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.calls = []
    httpd.reading = {"schemaVersion": 1, "ok": True, "count": 0, "sessionCount": 0, "readAt": 1, "sessions": []}
    def run(argv, cwd, timeout):
        httpd.calls.append((argv, cwd, timeout))
        return 0, json.dumps(httpd.reading), ""
    httpd.neon_sessions_runner = run
    httpd.claude_sessions_runner = run
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    worker.join()


def request(pane, path="/api/neon/sessions", method="GET", headers=None):
    client = http.client.HTTPConnection("127.0.0.1", pane.server_port, timeout=10)
    client.request(method, path, headers=headers or {})
    response = client.getresponse()
    payload = json.loads(response.read())
    code, headers = response.status, dict(response.getheaders())
    client.close()
    return code, headers, payload


@pytest.mark.parametrize("path, command", [
    ("/api/neon/sessions", ["neon_close", "--open", "--json"]),
    ("/api/claude/open-sessions", ["unbog", "show", "--json"]),
])
def test_count_route_is_fresh_and_uses_the_shared_child_without_a_time_limit(pane, path, command):
    code, headers, payload = request(pane, path)
    assert code == 200 and payload == pane.reading and headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers
    request(pane, path)
    assert len(pane.calls) == 2
    for argv, cwd, timeout in pane.calls:
        assert argv == ["bash", str(server.HERE.parent / "scripts" / "oc.sh"), *command]
        assert cwd == server.HERE.parent and timeout is None
        assert "--apply" not in argv


def test_count_and_unmatched_program_or_standing_names_are_preserved(pane):
    pane.reading = {"schemaVersion": 1, "ok": True, "count": 3, "sessionCount": 2, "readAt": 1, "sessions": [
        {"pid": 11, "execution_id": "agy-one", "program": "[ap:PROG01]", "label": "A program phrase", "onHostList": True},
        {"pid": 12, "execution_id": "agy-one", "program": "[ap:PROG01]", "label": "A program phrase", "onHostList": True},
        {"pid": 13, "program": None, "label": "quick session", "onHostList": False}]}
    assert request(pane)[2] == pane.reading


def test_claude_counts_distinct_sessions_not_shared_process_ids(pane):
    pane.reading = {"schemaVersion": 1, "ok": True, "count": 2, "readAt": 1, "sessions": [
        {"execution_id": "cc-one", "label": "An idle worker", "pid": 12, "owner": "host"},
        {"execution_id": "cc-two", "label": "An uncertain owner", "pid": 12, "owner": "unknown"}]}
    assert request(pane, "/api/claude/open-sessions")[2] == pane.reading


@pytest.mark.parametrize("reading", [
    {"schemaVersion": 1, "ok": True, "count": False, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 0, "sessions": [{"pid": 12, "label": "quick session"}]},
    {"schemaVersion": 1, "ok": True, "count": 1, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": -1, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 0, "sessionCount": False, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 1, "sessionCount": 0, "sessions": [{"pid": 1, "label": "quick session"}]},
    {"schemaVersion": 1, "ok": True, "count": 2, "sessionCount": 1, "sessions": [
        {"pid": 1, "execution_id": "agy-one", "label": "worker"},
        {"pid": 1, "execution_id": "agy-one", "label": "worker"}]},
])
def test_incomplete_reading_is_unavailable_never_a_zero(pane, reading):
    pane.reading = reading
    code, _, payload = request(pane)
    assert code == 502 and payload["ok"] is False and "count" not in payload


@pytest.mark.parametrize("reading", [
    {"schemaVersion": 1, "ok": True, "count": False, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 1, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 1, "sessions": [{"execution_id": "cc-one"}]},
    {"schemaVersion": 1, "ok": True, "count": 2, "sessions": [
        {"execution_id": "cc-one", "label": "worker"}, {"execution_id": "cc-one", "label": "worker"}]},
])
def test_incomplete_claude_reading_is_unavailable(pane, reading):
    pane.reading = reading
    code, _, payload = request(pane, "/api/claude/open-sessions")
    assert code == 502 and payload["ok"] is False and "count" not in payload


@pytest.mark.parametrize("path, runner", [
    ("/api/neon/sessions", "neon_sessions_runner"), ("/api/claude/open-sessions", "claude_sessions_runner"),
])
def test_census_failure_and_bad_output_do_not_leak_child_text_or_claim_zero(pane, path, runner):
    setattr(pane, runner, lambda *_, **__: (1, "PRIVATE_TOKEN=not a reading", "private stderr"))
    code, _, payload = request(pane, path)
    assert code == 502 and "count" not in payload and "PRIVATE_TOKEN" not in json.dumps(payload)
    setattr(pane, runner, lambda *_, **__: (1, json.dumps({"schemaVersion": 1, "ok": False, "error": "Census unavailable"}), ""))
    assert request(pane, path)[2]["ok"] is False
    def cannot_run(*_, **__):
        raise OSError("PRIVATE_TOKEN")
    setattr(pane, runner, cannot_run)
    assert "could not run" in request(pane, path)[2]["error"]


@pytest.mark.parametrize("path", ["/api/neon/sessions", "/api/claude/open-sessions"])
def test_origin_method_and_query_checks_happen_before_any_census(pane, path):
    assert request(pane, path, method="POST")[0] == 405
    assert request(pane, path + "?apply=1")[0] == 400
    assert request(pane, path, headers={"Origin": "http://foreign.invalid"})[0] == 403
    assert request(pane, path, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(pane, path, headers={"Host": "foreign.invalid"})[0] == 403
    assert pane.calls == []
