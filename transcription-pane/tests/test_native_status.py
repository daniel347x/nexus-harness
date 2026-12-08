"""🧬 The runtime-compatibility item's reading (native_status.py) and its route (GET /api/native/status).

No real oc.sh or native read ever runs: a runner stands in for the child, and the route test serves a throwaway
server on an ephemeral port, never the production 9911. HOME is pinned inside this test's tmp_path.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import http.client
import json
import os
import pathlib
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

PANE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PANE))
sys.path.insert(0, str(PANE.parent / "scripts"))
import native_status  # noqa: E402
import published_source  # noqa: E402
import server  # noqa: E402
import standing_agents  # noqa: E402

READING = {"schema": 1, "at": 1800000000.0, "inventory": "b1d5bb6b-41fb83e0",
           "items": [
               {"key": "service:manager-app", "kind": "service", "pid": 2249036, "unaccounted": 8,
                "agent_names": 8, "names": ["NO_PROXY"], "say": "The Manager App (pid 2249036) holds 8 name(s)."},
               {"key": "inventory", "kind": "inventory", "error": "InventoryError",
                "say": "The inventory this reading judges by does not load."}],
           "unread": ["host:native_surface"], "runtimes": {}}
SENTINEL = "opc-native-sentinel-DO-NOT-LEAK-8f31"


class Runner:
    """Stands in for run_child: answers the one verb, records every argv, cwd and timeout."""

    def __init__(self, reading=(0, READING)):
        self.reading = reading
        self.calls, self.lock = [], threading.Lock()

    def __call__(self, argv, cwd, timeout):
        with self.lock:
            self.calls.append((list(argv), str(cwd), timeout))
        answer = self.reading
        if isinstance(answer, Exception):
            raise answer
        code, body = answer
        return code, body if isinstance(body, str) else json.dumps(body), ""


def owner(runner=None, now=None):
    clock = (lambda: now[0]) if now is not None else (lambda: 1800000000.0)
    return native_status.NativeStatus(runner=runner or Runner(), clock=clock)


@pytest.fixture(autouse=True)
def scratch_home(monkeypatch, tmp_path):
    """Every import and read here runs with HOME inside this test's tmp_path, never Dan's real home."""
    real = pathlib.Path.home()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    assert pathlib.Path.home() == home and pathlib.Path.home() != real


def test_the_launcher_is_the_newest_published_scripts_oc_sh():
    expected = pathlib.Path(published_source.stable_entry("scripts/oc.sh", origin=native_status.__file__))
    assert native_status.SCHEMA == 1
    assert pathlib.Path(native_status.stable_oc_sh()) == expected
    assert expected.is_file(), "the published entry resolves to a real launcher"
    reader = native_status.NativeStatus(runner=Runner(), clock=lambda: 1800000000.0)
    assert pathlib.Path(reader.oc_sh) == expected, "one published entry, never the App's startup snapshot"
    assert reader.child_seconds == 60.0
    live = native_status.NativeStatus()
    assert live.runner is standing_agents.run_child and pathlib.Path(live.oc_sh) == expected
    assert isinstance(server._native, native_status.NativeStatus)


def test_one_child_per_read_and_the_reading_is_passed_through_untouched():
    runner = Runner(reading=(0, READING))
    code, payload = owner(runner).status()
    assert code == 200 and payload["ok"] is True and payload["cacheHit"] is False
    assert payload["reading"] == READING, "the CLI's own reading, nothing projected"
    assert payload["schemaVersion"] == native_status.SCHEMA
    assert isinstance(payload["readAt"], int)
    assert len(runner.calls) == 1, "one child, not a pair"
    argv, cwd, timeout = runner.calls[0]
    assert argv[:2] == ["bash", str(native_status.stable_oc_sh())]
    assert argv[2:] == ["native", "status", "--json"]
    assert pathlib.Path(cwd) == PANE.parent and timeout == 60.0


def test_a_good_reading_answers_again_for_45_s_and_a_failed_read_is_answered_never_kept():
    now = [1800000000.0]
    runner = Runner()
    reader = owner(runner, now)
    assert reader.status()[1]["cacheHit"] is False
    now[0] += 44
    assert reader.status()[1]["cacheHit"] is True and reader.status()[1]["reading"] == READING
    assert len(runner.calls) == 1, "the pages polling together share one child"
    now[0] += 2
    runner.reading = (None, "")
    code, failed = reader.status()
    assert code == 200 and failed["ok"] is False
    assert "no exit: stopped" in failed["error"] and "native status --json" in failed["error"]
    assert reader.status()[1]["cacheHit"] is False, "a failed read is never kept"
    runner.reading = (1, "Traceback (most recent call last): boom")
    assert "exit 1" in reader.status()[1]["error"]
    runner.reading = (0, "usage: oc_native.py")
    assert reader.status()[1]["error"].startswith("oc.sh native status --json gave output that is not")
    runner.reading = (0, {"schema": 1, "at": 0.0, "inventory": None, "unread": []})
    assert reader.status()[1]["ok"] is False, "an answer without a list of items is not a reading"
    runner.reading = RuntimeError("no bash")
    assert reader.status()[1]["ok"] is False


def test_a_failed_read_is_answered_and_its_error_carries_no_value(monkeypatch):
    monkeypatch.setenv("OPC_NATIVE_SENTINEL", SENTINEL)
    assert os.environ["OPC_NATIVE_SENTINEL"] == SENTINEL
    for answer in ((0, READING), (1, ""), (0, "usage: oc_native.py"), (None, "")):
        runner = Runner(reading=answer)
        payload = owner(runner, [1800000000.0]).status()[1]
        text = json.dumps(payload)
        assert SENTINEL not in text and "OPC_NATIVE_SENTINEL" not in text, "NP8: no environment value anywhere"
        assert all("OPC_NATIVE_SENTINEL" not in " ".join(call[0]) for call in runner.calls), "argv carries no environment"


def test_reads_in_flight_are_shared():
    reader_args = {}

    class Blocking:
        def __init__(self):
            self.calls = []
            self.started = threading.Event()
            self.release = threading.Event()

        def __call__(self, argv, cwd, timeout):
            self.calls.append(list(argv))
            self.started.set()
            assert self.release.wait(10)
            return 0, json.dumps(READING), ""

    runner = Blocking()
    reader = native_status.NativeStatus(runner=runner, clock=lambda: 1800000000.0)
    out = {}
    first = threading.Thread(target=lambda: out.__setitem__("a", reader.status(wait=10)))
    first.start()
    assert runner.started.wait(10)
    second = threading.Thread(target=lambda: out.__setitem__("b", reader.status(wait=10)))
    second.start()
    runner.release.set()
    first.join(10)
    second.join(10)
    assert len(runner.calls) == 1, "one read in flight, one child"
    assert out["a"][0] == out["b"][0] == 200
    assert out["a"][1]["reading"] == out["b"][1]["reading"] == READING
    assert out["a"][1]["cacheHit"] is False and out["b"][1]["cacheHit"] is False


@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.native_status = owner(Runner(reading=(0, READING)))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(httpd, path='/api/native/status', method='GET', headers=()):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    if 'Host' not in dict(headers):
        connection.putheader('Host', f'127.0.0.1:{httpd.server_port}')
    for key, value in headers:
        connection.putheader(key, value)
    connection.endheaders()
    response = connection.getresponse()
    raw = response.read()
    code = response.status
    connection.close()
    return code, json.loads(raw)


def test_route_answers_the_reading_and_refuses_methods_queries_preflight_and_foreign_origins(pane):
    code, payload = request(pane)
    assert code == 200 and payload["reading"] == READING and payload["cacheHit"] is False
    for path, method, want in (('/api/native/status', 'POST', 405), ('/api/native/status?refresh=1', 'GET', 400),
                               ('/api/native/status', 'OPTIONS', 403)):
        got, body = request(pane, path, method)
        assert got == want and body["ok"] is False, (path, method, got, body)
    for extra in ([('Origin', 'http://foreign.invalid')], [('Sec-Fetch-Site', 'cross-site')], [('Host', 'evil.example')]):
        assert request(pane, headers=extra)[0] == 403, extra
    assert len(pane.native_status.runner.calls) == 1, "only the one good read ran a child"
