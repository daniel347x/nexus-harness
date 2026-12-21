"""F1 rev 4 case 23: the real App route consumes the usage CLI's exit contract."""
import scratch_settings  # noqa: F401
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


@pytest.mark.parametrize("status, stdout, code", [
    (0, '{"schemaVersion": 1, "backend": "usage", "accounts": []}', 200),
    (1, '{"schemaVersion": 1, "backend": "usage", "status": "registry_error"}', 503),
    (2, '{"ok": false}', 503),
    (1, "{bad JSON", 503),
])
def test_usage_truth_child_exit_is_the_http_status(monkeypatch, status, stdout, code):
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        if kwargs.get("check") and status:
            raise subprocess.CalledProcessError(status, command, output=stdout)
        return SimpleNamespace(returncode=status, stdout=stdout, stderr="Private test error.")
    monkeypatch.setattr(server.subprocess, "run", run)
    handler = object.__new__(server.Handler)
    handler.command = "GET"
    handler.server = SimpleNamespace()
    handler._json = lambda code, body: (code, body)
    actual, body = handler._usage_route("account=claude:third")
    assert actual == code
    if stdout != "{bad JSON":
        assert body == json.loads(stdout)
    else:
        assert body["status"] == "request_failed"
    assert calls[0][0][-2:] == ["--account", "claude:third"]
