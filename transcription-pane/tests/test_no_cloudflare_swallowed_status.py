"""The App never sends 502 or 504: Cloudflare replaces those with its own HTML page and the App's JSON
(the real cause) is lost. Every reply passes Handler._send, which sends them as 503."""
import io
import sys
from pathlib import Path

PANE = Path(__file__).resolve().parents[1]
for _path in (str(PANE), str(PANE.parent / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import server  # noqa: E402


class _Stub:
    command = "GET"
    path = "/api/launch-manager"

    def __init__(self):
        self.status = None
        self.wfile = io.BytesIO()
        self.headers = {}

    def _gzip_accepted(self, ctype, body):
        return False

    def send_response(self, code):
        self.status = code

    def send_header(self, name, value):
        pass

    def end_headers(self):
        pass


def _sent(code):
    stub = _Stub()
    server.Handler._send(stub, code, b'{"error":"x"}')
    return stub.status, stub.wfile.getvalue()


def test_502_and_504_go_out_as_503_with_the_body_intact():
    assert _sent(502) == (503, b'{"error":"x"}')
    assert _sent(504) == (503, b'{"error":"x"}')


def test_other_statuses_unchanged():
    for code in (200, 400, 403, 404, 409, 500, 503):
        assert _sent(code)[0] == code
