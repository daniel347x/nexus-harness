"""Shared pytest guard for scripts/: no test may reach the LIVE Claude host.

The scripts find the host at its default socket unless OC_CLAUDE_HOST_SOCKET says otherwise, and oc_seat now asks the
Claude host about every socket it guards. Every test therefore starts with OC_CLAUDE_HOST_SOCKET pointing at a private
path where no host listens (a test that wants a host sets its own), and with the routing switch cleared.

It also holds the parallel mode's two hooks (`run_tests.sh --parallel N`): each xdist worker gets its own TMPDIR, and
the files in EXCLUSIVE_FILES carry the `exclusive` marker, so they run alone after the parallel pass.
"""
import json
import os
from pathlib import Path
import tempfile

import pytest

# The exclusive group: whole files that `run_tests.sh --parallel N` keeps out of the parallel pass and runs alone,
# serially and in their usual order, once it ends. A file belongs here when it asserts a wall-clock bound of two
# seconds or less or a two-sided wall-clock window, measures the code's own speed or event-loop lag, or runs a real
# process proof; or when its test ids differ from one collection to the next (xdist aborts the whole parallel pass
# unless every worker collects the same ids in the same order). A serial run (no --parallel) ignores the marker. A
# single test may carry @pytest.mark.exclusive.
EXCLUSIVE_FILES = {
    "test_claude_observations.py": "random ids: uuid.uuid4() in a parametrize (the cc- wait commands)",
    "test_claude_rows.py": "random ids: SqliteRows.empty()'s fresh epoch in a parametrize",
    "test_claude_frontdoor_door.py": "door answers within 1 s while the core's loop is held; 0.9-5 s restart window",
    "test_claude_questions_c2_views.py": "a 2 s polling window that must see 1-3 reads",
    "test_claude_reader_catalog.py": "0.9-3 s waits and sub-second wakes",
    "test_claude_reader_exit.py": "the END_GRACE window (1-3.5 s)",
    "test_claude_reader_failures.py": "event-loop lag (LOOP_LAG_BLOCKED_MS) and sub-1.5 s waits",
    "test_claude_reader_life.py": "a kill noticed within 2 s",
    "test_claude_reader_waits.py": "0.9-3 s waits and sub-second wakes",
    "test_claude_stdio_probe.py": "probe timeouts within 0.75 s and 2 s",
    "test_claude_syncer_group.py": "control frames wake within 0.5 s",
    "test_engine_check.py": "real requests answer within 1 s",
    "test_engine_deadline.py": "deadline windows (2-8 s)",
    "test_engine_meta.py": "performance budget: a pass over 5000 cards (0.05 s and 1 s bounds)",
    "test_memory_cap_native.py": "real runtimes in a disposable systemd namespace",
    "test_observer_budget_real.py": "real-process proof; a 0.3-2.5 s cleanup window",
    "test_oc_allocator_journal.py": "performance budget: reconcile within 0.1 s",
    "test_oc_allocator_price.py": "performance budget: a 100-row sweep within 5 s",
    "test_oc_cached_reads.py": "a cached read within 1 s",
    "test_oc_fork_packet.py": "0.33-0.9 s and 2.0-2.55 s windows",
    "test_oc_history_concurrency.py": "a concurrent writer finishes within 2 s",
    "test_oc_payload_proxy.py": "a relayed reply within 2 s",
    "test_oc_quick_reconnect_real.py": "real-process proof (a throwaway OpenCode server)",
    "test_oc_view_run.py": "a refusal within 1 s",
    "test_root_search_guard.py": "performance budget: the guard decides within 0.5 s",
}


def pytest_configure(config):
    """Register the `exclusive` marker; give each xdist worker its own TMPDIR beneath the runner's private one, so a
    fixed name under tempfile.gettempdir() (a lock, a staged file) is never shared between workers."""
    config.addinivalue_line("markers", "exclusive: runs alone after the parallel pass of run_tests.sh --parallel N")
    worker, base = os.environ.get("PYTEST_XDIST_WORKER"), os.environ.get("TMPDIR")
    if worker and base:
        own = Path(base) / worker
        own.mkdir(exist_ok=True)
        os.environ["TMPDIR"] = str(own)
        tempfile.tempdir = None


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Mark every test of an EXCLUSIVE_FILES file `exclusive`, before `-m` selects (hence tryfirst)."""
    here = Path(__file__).parent
    for item in items:
        try:
            name = Path(item.path).relative_to(here).as_posix()
        except ValueError:
            continue
        if name in EXCLUSIVE_FILES:
            item.add_marker(pytest.mark.exclusive)


@pytest.fixture(autouse=True)
def _no_live_card_queue_child(monkeypatch):
    """A done card must never start the real detached queue writer from an offline test."""
    import oc_allocator_queue
    monkeypatch.setattr(oc_allocator_queue, "card_done", lambda program: None)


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
def _private_standing_agent_state(tmp_path, monkeypatch):
    """Steering and status tests read and write only private inbox and allocator registrations."""
    import oc_allocator_agent
    import oc_inbox_agent
    monkeypatch.setattr(oc_allocator_agent, "STATE_DIR", tmp_path / "allocator-agent")
    monkeypatch.setattr(oc_inbox_agent, "STATE_DIR", tmp_path / "inbox-agent")


@pytest.fixture(autouse=True)
def _private_engine_store(tmp_path, monkeypatch):
    """No test may open the live engine store or read another declarations file: Store.open() finds its folder here
    (scripts/engine/store.py, OC_ENGINE_DIR), and the standing roles are the shipped ones unless a test says otherwise.

    The store is the test's own, so the inbox's Seats on it (oc_inbox_agent.seats(), kept one per store path for the
    life of a process) are too: they are closed when the test ends, whichever thread opened them (oc_managers reads the
    inbox through asyncio.to_thread; any thread may use or close an engine store). Kept, every such test would leave its
    store open (three descriptors: the file, -wal and -shm) to the end of the run; a long run passes descriptor 1023,
    and select() refuses a socket numbered above it (the payload proxy's tests then fail, spin and hang)."""
    import oc_inbox_agent
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")   # a Door built without fakes refuses: no test reaches a live session
    opened: dict = {}
    monkeypatch.setattr(oc_inbox_agent, "_SEATS", opened)
    yield
    for seats in opened.values():
        seats.store.close()
    opened.clear()


@pytest.fixture(autouse=True)
def _no_live_seat_posture(monkeypatch):
    """No quick launch under test reads the live allocator posture or ladders (oc_seat_posture); its own tests opt in."""
    monkeypatch.setenv("OC_SEAT_POSTURE", "off")


@pytest.fixture(autouse=True)
def _no_live_status_page(monkeypatch):
    """No delivery-table classification under test reads the live status page [ap:153CP4] for a program's class
    (engine.seats.policy.critical_programs); a test that needs a critical program patches that reader. The table is the
    shipped one unless a test says otherwise."""
    monkeypatch.setenv("OC_STATUS_PAGE", "off")
    monkeypatch.delenv("OC_DELIVERY_TABLE", raising=False)


@pytest.fixture(autouse=True)
def _private_first_input_records(tmp_path, monkeypatch):
    """No quick start under test writes the live first-input records (oc_seat.record_first_input)."""
    monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(tmp_path / "first-inputs"))


@pytest.fixture(autouse=True)
def _private_archive_cut_ledger(tmp_path, monkeypatch):
    """No test may append a cut to the live cut ledger: archive_daily would try to archive it."""
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path / "archive" / "cuts.jsonl"))


@pytest.fixture(autouse=True)
def _private_export_settings(tmp_path, monkeypatch):
    """No test may reach the live nexus-data: the export is not set up unless a test points this at its own file."""
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(tmp_path / "no-export" / "export.json"))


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


@pytest.fixture(autouse=True)
def _no_live_workflowy_daemon(monkeypatch):
    """The default Workflowy clients find the LIVE daemon by themselves (the broker token file, OpenCode's MCP config);
    the host's stdlib publisher can now use them. A test reaches only the daemon it names in WORKFLOWY_MCP_URL (or by
    patching _mcp_url); anything else fails at once, before a connection: never a live read or write, never a hang."""
    import os
    import oc_common
    import oc_view
    def fixture_only():
        url = os.environ.get("WORKFLOWY_MCP_URL")
        if not url:
            raise RuntimeError("tests never reach the live Workflowy daemon: set WORKFLOWY_MCP_URL to a fixture")
        return url
    monkeypatch.setattr(oc_view, "_mcp_url", fixture_only)
    monkeypatch.setattr(oc_common, "_mcp_url", fixture_only)


@pytest.fixture(autouse=True)
def _no_live_conductor_resolution(monkeypatch):
    """The host's default current-Conductor resolver reads live Workflowy and OpenCode (a post-switch Conductor
    notice, a report's route). Tests inject their own; one that reaches the default here fails as unresolved."""
    from claude_headless import observer_recovery
    async def refuse(program):
        raise RuntimeError("tests inject the current-Conductor resolver; the live one is never called")
    monkeypatch.setattr(observer_recovery, "resolve_current_conductor", refuse)


@pytest.fixture(autouse=True)
def _no_live_meta(monkeypatch):
    """A command-line reader asks the live Meta through oc_meta.open_meta (the live store and the production feeds:
    OpenCode's server, the Claude host, Workflowy). Its tests inject the real Meta on in-memory adapters
    (test_engine_meta.meta_over); one that reaches the live opener fails at once, before any read."""
    import oc_meta
    def refuse(**_):
        raise RuntimeError("tests ask the real Meta on in-memory adapters (test_engine_meta.meta_over); "
                           "the live one is never opened")
    monkeypatch.setattr(oc_meta, "open_meta", refuse)


@pytest.fixture(autouse=True)
def _no_live_meter_wake(tmp_path, monkeypatch):
    """A stale meter's reading starts a detached wake (a model call through the live OpenCode, a systemd unit, a
    native Claude renewal). Tests keep its claims private and its default detached start inert; a test of the
    wake itself injects its own spawn or runs the hook directly."""
    import oc_usage_wake
    monkeypatch.setattr(oc_usage_wake, "WAKE_DIR", tmp_path / "meter-wake")
    monkeypatch.setattr(oc_usage_wake, "_SPAWN", lambda *args, **kwargs: None)
