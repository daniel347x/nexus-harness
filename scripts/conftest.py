"""Shared pytest guard for scripts/: no test may reach the LIVE Claude host.

The scripts find the host at its default socket unless OC_CLAUDE_HOST_SOCKET says otherwise, and oc_seat now asks the
Claude host about every socket it guards. Every test therefore starts with OC_CLAUDE_HOST_SOCKET pointing at a private
path where no host listens (a test that wants a host sets its own), and with the routing switch cleared.
"""
import pytest


@pytest.fixture(scope="session")
def _no_claude_host_socket(tmp_path_factory):
    return str(tmp_path_factory.mktemp("no-claude-host") / "host.sock")


@pytest.fixture(autouse=True)
def _no_live_claude_host(_no_claude_host_socket, monkeypatch):
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", _no_claude_host_socket)
    monkeypatch.delenv("OC_CLAUDE_BACKEND", raising=False)
