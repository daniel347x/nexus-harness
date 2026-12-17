"""The App's /api/claude/control route against the real Host.dispatch (host_contract.ContractHost).

It used to call host.call(operation, session=sid, ...) while the dispatcher pops "execution_id", so every
interrupt from the App failed with a hidden KeyError, healthy sessions included."""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import server  # noqa: E402
from host_contract import ContractHost  # noqa: E402
from test_claude_subagents import _DoorVerifier, _RoomDouble  # noqa: E402

CC = "cc-11111111-2222-4333-8444-555555555555"
AGY = "agy-11111111-2222-4333-8444-555555555555"


def _row(sid, engine):
    return {"id": sid, "engine": engine, "role": "manager", "generation": 4, "process": "alive",
            "close_requested_at": None}


class ControlRouteContract(unittest.TestCase):
    def setUp(self):
        self.host = ContractHost()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.room = _RoomDouble({CC: _row(CC, "claude"), AGY: _row(AGY, "antigravity")})
        self.httpd.access_verifier = _DoorVerifier()
        self.httpd.host = self.host
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def control(self, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=15)
        conn.request("POST", "/api/claude/control", body=json.dumps(body).encode(),
                     headers={"Content-Type": "application/json", "Cf-Access-Jwt-Assertion": "fixture-dan-door"})
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_interrupt_reaches_the_host_with_execution_id_and_generation(self):
        status, reply = self.control({"targetRef": CC, "generation": 4, "operation": "interrupt"})
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.host.reached, [("interrupt", {"execution_id": CC, "generation": 4})])

    def test_apply_effort_reaches_the_host_with_the_effort(self):
        status, reply = self.control({"targetRef": CC, "generation": 4, "operation": "apply_effort", "effort": "max"})
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.host.reached, [("apply_effort", {"execution_id": CC, "generation": 4, "effort": "max"})])

    def test_neon_has_no_interrupt_and_says_so(self):
        status, reply = self.control({"targetRef": AGY, "generation": 4, "operation": "interrupt"})
        self.assertEqual(status, 409, reply)
        self.assertEqual(self.host.reached, [])


if __name__ == "__main__":
    unittest.main()
