"""A test owns every list follower it starts; no daemon leaks into later mocks."""
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def owned_claude_list_followers(monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import claude_live
    original = claude_live.ClaudeList.__init__
    owned = []

    def create(store, *args, **kwargs):
        original(store, *args, **kwargs)
        owned.append(store)

    monkeypatch.setattr(claude_live.ClaudeList, '__init__', create)
    yield
    for store in owned:
        store.close()
    for store in owned:
        thread = store.thread
        if thread is not None and thread.is_alive():
            thread.join(0.2)
