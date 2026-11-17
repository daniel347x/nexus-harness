"""Fresh look reader sharing and diagnostic timing checks, entirely offline."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import allocator_actuation as actuation
import oc_allocator_loop as loop


@pytest.mark.parametrize("envelope", [
    {"sessions": [], "asOf": "fixed"},
    {"status": "partial", "notes": ["One runtime is unreadable."], "sessions": [
        {"sid": "b", "program": "[ap:MDQ6N8]", "role": "worker", "seat_role": "implementer", "pool": "chatgpt"},
        {"sid": "a", "program": "mdq6n8", "role": "conductor", "pool": "claude"},
        {"sid": "c", "program": "[ap:MDQ6N8]", "role": "unknown"},
        {"sid": "d", "program": "[ap:OTHER1]", "role": "quick worker"},
        None, {"sid": "missing"}]},
    {"sessions": [{"sid": "a", "program": "job:invalid", "role": "helper"}]},
    {"status": "error", "sessions": [], "error": "The runtime is unavailable."},
    {"sessions": [{"program": "[ap:MDQ6N8]"}]},
])
def test_p2_running_projection_matches_standalone_without_observing(monkeypatch, envelope):
    before = copy.deepcopy(envelope)
    receipt = {"exit_code": 0, "error": None, "stderr": "", "stdout": json.dumps(envelope)}
    calls = []
    monkeypatch.setattr(actuation, "_invoke", lambda args: calls.append(args) or copy.deepcopy(receipt))
    expected = actuation.count_lines("[ap:MDQ6N8]")
    actual = actuation.count_lines_from_running("[ap:MDQ6N8]", envelope)
    assert actual == expected
    assert calls == [["view", "--running", "--json", "--no-workflowy"]]
    assert envelope == before


@pytest.mark.parametrize("failed", [False, True])
def test_p2_live_counts_share_observation_or_retain_per_root_fallback(monkeypatch, tmp_path, failed):
    programs = {"programs": [{"key": "queue", "program": "[ap:MDQ6N8]"}]}
    files = {"programs": programs, "prices": {}, "windows": []}
    args = SimpleNamespace(now=42, statements=None, programs="programs", prices="prices",
                           windows="windows", usage=None, running=None)
    monkeypatch.setattr(loop, "read_json", lambda path: copy.deepcopy(files[str(path)]))
    envelope = {"sessions": [{"sid": "a", "program": "[ap:OTHER1]", "role": "helper"}]}
    calls = []
    def launch(args):
        calls.append(args)
        if failed:
            raise ValueError("The observation failed.")
        return copy.deepcopy(envelope)
    monkeypatch.setattr(loop, "_launch", launch)
    fallback = []
    monkeypatch.setattr(actuation, "count_lines",
                        lambda root: fallback.append(root) or {"lines": None, "status": "error"})
    result = loop.read_live(args, {})
    assert len(calls) == 1
    if failed:
        assert fallback == ["[ap:MDQ6N8]"]
        assert result[4]["queue"]["lines"] is None
    else:
        assert fallback == []
        assert set(result[4]) == {"queue", "[ap:OTHER1]"}
        assert result[4]["[ap:OTHER1]"]["seat_count"] == 1
        assert result[3] == envelope
