"""The explicit Neon counter route runs only the fixed read-only census, with no deadline or cache."""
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
    httpd.reading = {"schemaVersion": 1, "ok": True, "count": 0, "readAt": 1, "sessions": []}
    def run(argv, cwd, timeout):
        httpd.calls.append((argv, cwd, timeout))
        return 0, json.dumps(httpd.reading), ""
    httpd.neon_sessions_runner = run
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


def test_count_route_is_fresh_and_uses_the_shared_child_without_a_time_limit(pane):
    code, headers, payload = request(pane)
    assert code == 200 and payload == pane.reading and headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers
    request(pane)
    assert len(pane.calls) == 2
    for argv, cwd, timeout in pane.calls:
        assert argv == ["bash", str(server.HERE.parent / "scripts" / "oc.sh"), "neon_close", "--open", "--json"]
        assert cwd == server.HERE.parent and timeout is None
        assert "--apply" not in argv


def test_count_and_unmatched_program_or_standing_names_are_preserved(pane):
    pane.reading = {"schemaVersion": 1, "ok": True, "count": 2, "readAt": 1, "sessions": [
        {"pid": 12, "program": "[ap:PROG01]", "label": "A program phrase", "onHostList": True},
        {"pid": 13, "program": None, "label": "quick session", "onHostList": False}]}
    assert request(pane)[2] == pane.reading


@pytest.mark.parametrize("reading", [
    {"schemaVersion": 1, "ok": True, "count": False, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 0, "sessions": [{"pid": 12, "label": "quick session"}]},
    {"schemaVersion": 1, "ok": True, "count": 1, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": -1, "sessions": []},
])
def test_incomplete_reading_is_unavailable_never_a_zero(pane, reading):
    pane.reading = reading
    code, _, payload = request(pane)
    assert code == 502 and payload["ok"] is False and "count" not in payload


def test_census_failure_and_bad_output_do_not_leak_child_text_or_claim_zero(pane):
    pane.neon_sessions_runner = lambda *_, **__: (1, "PRIVATE_TOKEN=not a reading", "private stderr")
    code, _, payload = request(pane)
    assert code == 502 and "count" not in payload and "PRIVATE_TOKEN" not in json.dumps(payload)
    pane.neon_sessions_runner = lambda *_, **__: (1, json.dumps({"schemaVersion": 1, "ok": False, "error": "Process table unavailable"}), "")
    assert request(pane)[2] == {"schemaVersion": 1, "ok": False, "error": "Process table unavailable"}


def test_origin_method_and_query_checks_happen_before_any_census(pane):
    assert request(pane, method="POST")[0] == 405
    assert request(pane, path="/api/neon/sessions?apply=1")[0] == 400
    assert request(pane, headers={"Origin": "http://foreign.invalid"})[0] == 403
    assert request(pane, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(pane, headers={"Host": "foreign.invalid"})[0] == 403
    assert pane.calls == []
