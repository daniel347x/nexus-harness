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


@pytest.mark.parametrize("status, stdout, accepted", [
    (0, '{"ok": true}', True),
    (1, '{"ok": false, "status": "not_known", "access": "lapsed"}', True),
    (2, '{"ok": false}', False),
    (1, "{bad JSON", False),
])
def test_rev4_c23_cli_non_success_is_still_a_usage_reading(monkeypatch, status, stdout, accepted):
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
    if accepted:
        assert handler._usage_route("account=third") == (200, json.loads(stdout))
    else:
        with pytest.raises((subprocess.CalledProcessError, ValueError)):
            handler._usage_route("account=third")
    assert calls[0][0][-2:] == ["--account", "third"]
