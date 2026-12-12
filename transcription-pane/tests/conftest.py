"""A test owns every list follower it starts; no daemon leaks into later mocks."""
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _private_engine_store(tmp_path, monkeypatch):
    """No test may open the live engine store or read another declarations file: Store.open() finds its folder here
    (scripts/engine/store.py, OC_ENGINE_DIR), and the standing roles are the shipped ones unless a test says otherwise.

    Parity with scripts/conftest.py:_private_engine_store: isolates OC_ENGINE_DIR, unsets OC_STANDING_ROLES, disables
    live sends via OC_ENGINE_SENDS="off", and keeps oc_inbox_agent._SEATS per-test with stores closed on teardown."""
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import oc_inbox_agent
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    opened: dict = {}
    monkeypatch.setattr(oc_inbox_agent, "_SEATS", opened)
    yield
    for seats in opened.values():
        seats.store.close()
    opened.clear()


@pytest.fixture(autouse=True)
def no_live_neon_quota_reads(monkeypatch, tmp_path):
    """No ordinary unit test may spend a live Neon quota read (one global hourly allowance).

    The App's Neon batch reads the existing subscription reader; the native command itself is
    replaced offline and its private state lives under this test's tmp_path. A test that needs a
    batch injects run_neon instead of reaching the real reader.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import oc_usage_neon
    state = tmp_path / "neon-native-state"
    state.mkdir()
    monkeypatch.setattr(oc_usage_neon, "NATIVE_STATE", state / "neon-native-quota.json")

    def offline(*args, **kwargs):
        raise RuntimeError("native Neon quota reads are disabled in tests")
    monkeypatch.setattr(oc_usage_neon, "_native_command", offline)
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "subscriptions.json"))


@pytest.fixture(autouse=True)
def no_live_crunch_policy(monkeypatch):
    """No test reads the published crunch file (config/claude-crunch.json through claude_crunch): a boom default is
    the environment's or the built-in one unless a test injects its own policy."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import claude_crunch
    monkeypatch.setattr(claude_crunch, "_read", lambda: {})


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


@pytest.fixture(autouse=True)
def owned_app_room_hubs(monkeypatch):
    """Each isolated engine directory owns its Hub and closes every reader thread it starts."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app_room_hub
    original = app_room_hub.AppRoomHub.__init__
    previous = app_room_hub._default_hub
    app_room_hub.set_hub(None)
    owned = []

    def create(hub, *args, **kwargs):
        original(hub, *args, **kwargs)
        owned.append(hub)

    monkeypatch.setattr(app_room_hub.AppRoomHub, "__init__", create)
    yield
    for hub in owned:
        hub.stop()
    app_room_hub.set_hub(previous)
