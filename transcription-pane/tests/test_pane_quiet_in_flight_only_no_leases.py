"""`GET /api/pane-quiet` answers solely from this process's own in-flight mutation requests.

No browser lease, grace period, quiet-time heuristic or lease table is consulted or exists: the
only owner is `PaneActivity.begin`/`end`/`snapshot`, counted around a real mutating request, and
the answer is empty the moment the request finishes. Both sides are exercised: the live route
over real HTTP while a press is genuinely in flight, and the class's own surface (no lease, no
clock, no expiry).
"""
from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import inspect
import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest

PANE = Path(__file__).resolve().parents[1]
ROOT = PANE.parent
for _path in (str(PANE), str(ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from engine.app import schema as app_schema  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import server  # noqa: E402  (the real Handler and PaneActivity)


class RoomDouble:
    """The Room facade as these routes use it: no recorded session is needed here."""

    def session(self, sid):
        return {"ok": False, "error": {"code": "not_found"}}


class GatedMail:
    """The Mail owner, held inside its send until the test has read the live in-flight answer."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def send(self, **fields):
        self.calls.append(fields)
        self.entered.set()
        self.release.wait(timeout=10)  # the test's own gate, never part of the App
        return {"id": 1, "key": fields["key"], "to": fields["to"]}, True


class AppServer:
    """The real Handler over real HTTP on loopback, with only its owners injected."""

    def __init__(self, **owners):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        for name, owner in owners.items():
            setattr(self.httpd, name, owner)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def call(self, method, path, body=None):
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        fields = {"Content-Type": "application/json"} if payload is not None else {}
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=10)
        try:
            connection.request(method, path, body=payload, headers=fields)
            response = connection.getresponse()
            raw = response.read()
            answer = (json.loads(raw) if raw and response.getheader("Content-Type", "").startswith("application/json")
                      else None)
            return response.status, answer
        finally:
            connection.close()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def app():
    started = []

    def start(**owners):
        instance = AppServer(**owners)
        started.append(instance)
        return instance

    yield start
    for instance in started:
        instance.close()


@pytest.fixture
def engine_store():
    """Private tmp_path engine store so POST /api/send reaches GatedMail cleanly."""
    owner = Store.open(create=True)
    state_schema.ensure(owner)
    app_schema.ensure(owner)
    try:
        yield owner
    finally:
        owner.close()


def test_pane_quiet_reads_the_apps_own_in_flight_requests(app, engine_store):
    mail = GatedMail()
    local = app(store=engine_store, room=RoomDouble(), mail=mail)
    replied = {}

    def press():
        replied["answer"] = local.call("POST", "/api/send", {
            "target": "role:primary", "messageUuid": "in-flight-1", "submitted": "hello"})

    worker = threading.Thread(target=press, daemon=True)
    worker.start()
    try:
        assert mail.entered.wait(timeout=10)
        status, reply = local.call("GET", "/api/pane-quiet")
        assert status == 200
        assert reply["quiet"] is False
        assert reply["busy"] == ["/api/send request in flight (1)"]
        assert set(reply) == {"quiet", "busy", "companion_source", "nexus_source"}, "no lease table rides along"
    finally:
        mail.release.set()
        worker.join(timeout=10)
    assert replied["answer"][0] == 200
    for _ in range(1000):
        if server._activity.snapshot()["quiet"]:
            break
        time.sleep(0)  # yield the GIL; a test handshake, never a production wait
    status, reply = local.call("GET", "/api/pane-quiet")
    assert (status, reply["quiet"], reply["busy"]) == (200, True, [])


def test_pane_activity_counts_nested_requests_and_never_a_lease():
    activity = server.PaneActivity()
    assert not hasattr(activity, "lease") and not hasattr(server.PaneActivity, "KINDS")
    activity.begin("/api/marks/stars")
    activity.begin("/api/marks/stars")
    assert activity.snapshot() == {"quiet": False, "busy": ["/api/marks/stars request in flight (2)"]}
    activity.end("/api/marks/stars")
    assert activity.snapshot()["busy"] == ["/api/marks/stars request in flight (1)"]
    activity.end("/api/marks/stars")
    assert activity.snapshot() == {"quiet": True, "busy": []}
    source = inspect.getsource(server.PaneActivity)
    assert not re.search(r"\btime\b|monotonic|expire", source)
    assert "LEASE_SECONDS" not in (PANE / "server.py").read_text()


def test_pane_activity_route_is_gone(app):
    local = app(room=RoomDouble())
    status, reply = local.call("POST", "/api/pane-activity", {"path": "/api/send"})
    assert (status, reply["status"]) == (404, "not_found")
    status, reply = local.call("GET", "/api/pane-activity")
    assert (status, reply["status"]) == (404, "not_found")
    assert "/api/pane-activity" not in server.MUTATION_PATHS
    assert server.write_class("/api/pane-activity") is None
