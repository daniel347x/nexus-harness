"""Shared pytest guard for scripts/: no test may reach the LIVE Claude host.

The scripts find the host at its default socket unless OC_CLAUDE_HOST_SOCKET says otherwise, and oc_seat now asks the
Claude host about every socket it guards. Every test therefore starts with OC_CLAUDE_HOST_SOCKET pointing at a private
path where no host listens (a test that wants a host sets its own), and with the routing switch cleared.
"""
import pytest
import json


@pytest.fixture(autouse=True)
def _private_stream_native_root(tmp_path, monkeypatch):
    """Keep native facts private per test, including runs with an explicit native-root override."""
    monkeypatch.setenv("OC_STREAM_NATIVE_ROOT", str(tmp_path / "stream-native"))


@pytest.fixture(autouse=True)
def _scratch_history_settings(tmp_path, tmp_path_factory, monkeypatch):
    """Isolate marks/locks without adding the guard's config to a test's output directory."""
    import oc_history_settings
    paths = {key: str(tmp_path / value) for key, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'),
        ('archive_path', 'history/archive.sqlite3'), ('export_dir', 'exports'))}
    # Mark-path tests use tmp_path; only the guard's own config belongs elsewhere.
    config = tmp_path_factory.mktemp('history-settings') / 'history-settings.json'
    config.write_text(json.dumps(paths), encoding='utf-8')
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    for key in ('library_dir', 'lock_dir'):
        monkeypatch.setitem(oc_history_settings.DEFAULTS, key, paths[key])


@pytest.fixture(scope="session")
def _no_claude_host_socket(tmp_path_factory):
    return str(tmp_path_factory.mktemp("no-claude-host") / "host.sock")


@pytest.fixture(autouse=True)
def _no_live_claude_host(_no_claude_host_socket, monkeypatch):
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", _no_claude_host_socket)
    monkeypatch.delenv("OC_CLAUDE_BACKEND", raising=False)


@pytest.fixture(autouse=True)
def _no_live_doorbell_registry(tmp_path, monkeypatch):
    """No test may read the calling session's identity or write the live doorbell registry (oc_doorbell): a test run
    from a Manager's own shell would otherwise register (or close) that Manager's doorbells."""
    for name in ("CC_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID", "CLAUDE_PID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OC_DOORBELL_DIR", str(tmp_path / "doorbells"))


@pytest.fixture(autouse=True)
def _no_live_account_selection(monkeypatch):
    """No test may read the machine's live Claude account selection or credential file: every reading is the default
    login at epoch 0 unless the test passes `account=` explicitly (or patches this again). Otherwise a run made after
    Dan switches accounts would read his current login — and legacy frames with no account would stop counting."""
    from pathlib import Path
    import oc_backend
    monkeypatch.setattr(oc_backend, "selected_account", lambda: dict(oc_backend.DEFAULT_ACCOUNT))
    monkeypatch.setattr(oc_backend, "credentials_path", lambda account=None: Path(
        (account or oc_backend.DEFAULT_ACCOUNT).get("config_dir") or Path.home() / ".claude") / ".credentials.json")


@pytest.fixture(autouse=True)
def _no_live_quota_usage(monkeypatch):
    """Admission tests inject entitlement, never read a real account's OAuth endpoint/cache."""
    import oc_backend
    monkeypatch.setattr(oc_backend, "_quota_usage", lambda account, now: {"ok": False})
