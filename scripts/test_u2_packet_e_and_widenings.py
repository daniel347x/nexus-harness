"""Focused acceptance tests for Unit 2 repairs, packet-e producer (D-2, D-3, B2, U1/CQ-7i-2), and Unit 5/F4 widenings."""
from __future__ import annotations

from pathlib import Path

from claude_headless import client as claude_client
from claude_headless import host as claude_host


def test_client_default_socket_path_reads_host_socket_path_at_instantiation(tmp_path, monkeypatch):
    """Q&A [ap:2NH49M]: top-level import of claude_headless.client must still honor later host.SOCKET_PATH patches."""
    live_default = Path.home() / ".local" / "state" / "opencode-companion" / "claude-headless" / "host.sock"
    patched = tmp_path / "isolated-host.sock"
    monkeypatch.setattr(claude_host, "SOCKET_PATH", patched)

    default_client = claude_client.Client()
    assert Path(default_client.socket_path) == patched
    assert Path(default_client.socket_path) != live_default

    explicit = tmp_path / "explicit-host.sock"
    explicit_client = claude_client.Client(explicit)
    assert Path(explicit_client.socket_path) == explicit
