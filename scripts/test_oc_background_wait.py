"""The shared loaded-location shell read: one observation, exact ownership, no boot or guessed coverage."""
from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_client as C


def shell(sid="ses_wait", *, status="running", ident="sh_wait"):
    return {"id": ident, "status": status, "command": "bash oc_seat.sh wait ses_worker --max 3000",
            "metadata": {"sessionID": sid}}


def test_registry_reads_each_loaded_directory_once_and_groups_only_running_owned_shells():
    calls = []
    mine, other = shell(), shell("ses_other", ident="sh_other")

    def get(path, timeout):
        calls.append((path, timeout))
        if path == "/api/debug/location":
            return {"data": [{"directory": "/a space"}, {"directory": "/b"}, {"directory": "/b"}]}
        directory = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)["location[directory]"][0]
        return {"data": [mine, shell(status="completed"), shell(sid=None)]} if directory == "/a space" else [other]

    assert C.oc_running_shells(get=get) == {"ses_wait": [mine], "ses_other": [other]}
    assert [path for path, _ in calls] == ["/api/debug/location",
                                          "/api/shell?location%5Bdirectory%5D=%2Fa+space",
                                          "/api/shell?location%5Bdirectory%5D=%2Fb"]
    assert all(0 < timeout <= 5 for _, timeout in calls)


@pytest.mark.parametrize("selected,expected", [(["/evicted"], {}), (["/loaded"], {"ses_wait": [shell()]})])
def test_a_seat_scope_never_boots_an_evicted_directory(selected, expected):
    calls = []

    def get(path, timeout):
        calls.append(path)
        return [{"directory": "/loaded"}] if path == "/api/debug/location" else [shell()]

    assert C.oc_running_shells(directories=selected, get=get) == expected
    assert len(calls) == (2 if expected else 1)
    assert not any("evicted" in path for path in calls)


@pytest.mark.parametrize("failure", ["location timeout", "bad locations", "shell timeout", "bad shells"])
def test_unreadable_registry_raises_instead_of_returning_an_empty_or_live_observation(failure):
    def get(path, timeout):
        if path == "/api/debug/location":
            if failure == "location timeout":
                raise TimeoutError("fixture location timeout")
            return {} if failure == "bad locations" else [{"directory": "/work"}]
        if failure == "shell timeout":
            raise TimeoutError("fixture shell timeout")
        return {}

    with pytest.raises((TimeoutError, ValueError)):
        C.oc_running_shells(get=get)


def test_one_total_deadline_bounds_the_read_without_retrying_or_booting_more_locations(monkeypatch):
    times = iter([10.0, 11.0, 16.0])
    monkeypatch.setattr(C.time, "monotonic", lambda: next(times))
    calls = []

    def get(path, timeout):
        calls.append((path, timeout))
        return [{"directory": "/work"}]

    with pytest.raises(TimeoutError, match="shell registry deadline"):
        C.oc_running_shells(timeout=5, get=get)
    assert calls == [("/api/debug/location", 4.0)]
