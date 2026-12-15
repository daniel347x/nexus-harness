"""Shared pytest guard for scripts/: no test may reach the LIVE Claude host.

The scripts find the host at its default socket unless OC_CLAUDE_HOST_SOCKET says otherwise, and oc_seat now asks the
Claude host about every socket it guards. Every test therefore starts with OC_CLAUDE_HOST_SOCKET pointing at a private
path where no host listens (a test that wants a host sets its own), and with the routing switch cleared.

It also holds the parallel mode's two hooks (`run_tests.sh --parallel N`): each xdist worker gets its own TMPDIR, and
the files and tests in EXCLUSIVE carry the `exclusive` marker, so they run alone after the parallel pass.

No test may open the live engine store either: every test's store is its own (OC_ENGINE_DIR, below), and a SQLite
connection to the account's live engine.sqlite3, by any path, URI or OC_ENGINE_DIR, is refused and fails its test.
"""
import contextlib
from importlib.abc import MetaPathFinder
import json
import os
from pathlib import Path
import sys
import tempfile
import urllib.parse

import pytest


# @beacon[
#   id=oc-conftest@_no_live_neon_quota,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse Neon quota guard: eagerly imports oc_usage_neon, redirects NATIVE_STATE into per-test tmp_path, and replaces _native_command with a RuntimeError so offline tests never spend the live hourly native quota read.,
# ]
@pytest.fixture(autouse=True)
def _no_live_neon_quota(tmp_path, monkeypatch):
    """Offline tests never consume Dan's one hourly native quota read or its real attempt state."""
    import oc_usage_neon
    monkeypatch.setattr(oc_usage_neon, "NATIVE_STATE", tmp_path / "neon-native-quota.json")
    def offline():
        raise RuntimeError("Native quota is offline in tests")
    monkeypatch.setattr(oc_usage_neon, "_native_command", offline)


@pytest.fixture(autouse=True)
def _no_live_neon_login(tmp_path, monkeypatch):
    """Offline tests never read Dan's live Neon login file (~/.gemini/antigravity-cli/antigravity-oauth-token);
    a test exercising login_account sets OC_NEON_LOGIN_PATH or writes to this private fixture path."""
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(tmp_path / "neon-oauth-token.json"))

# The exclusive group: what `run_tests.sh --parallel N` keeps out of the parallel pass and runs alone, serially and in
# its usual order, once that pass ends. An entry is a whole file ("test_x.py") or one test function, every one of its
# parametrizations ("test_x.py::test_y", "test_x.py::Class::test_y"). A test belongs here when it asserts a wall-clock
# bound of two seconds or less or a two-sided wall-clock window, measures the code's own speed or event-loop lag, or
# runs a real-process proof; or when its ids differ from one collection to the next (xdist refuses the whole parallel
# pass unless every worker collects the same ids in the same order). A whole file is listed when it is that proof
# throughout. A serial run (no --parallel) ignores the marker; @pytest.mark.exclusive on a test does the same as an
# entry. test_run_tests.py checks that every entry still names a file and a test that exist.
EXCLUSIVE = {
    "test_claude_frontdoor_door.py": "answers within 1 s while the core's loop is held; a 0.9-5 s restart window",
    "test_claude_observations.py::test_current_and_legacy_full_effect_grammar":
        "random ids: uuid.uuid4() in its parametrize",
    "test_claude_questions_c2_views.py::test_the_tripwire_stops_asking_at_its_timeout":
        "a 2 s window that must see 1-3 asks",
    "test_claude_reader_catalog.py": "0.9-3 s waits and sub-second wakes",
    "test_claude_reader_exit.py": "the END_GRACE window (1-3.5 s)",
    "test_claude_reader_failures.py": "event-loop lag (LOOP_LAG_BLOCKED_MS) and sub-1.5 s waits",
    "test_claude_reader_life.py": "a kill noticed within 2 s",
    "test_claude_reader_waits.py": "0.9-3 s waits and sub-second wakes",
    "test_claude_stdio_probe.py::test_failed_slow_or_unavailable_proof_launches_on_pipes_and_warns_dan_once":
        "a slow proof is cut within 2 s",
    "test_claude_stdio_probe.py::test_timeout_requires_matching_replies_and_exit_kills_only_its_pid":
        "a 0.75 s timeout",
    "test_claude_syncer_group.py::test_an_inline_start_removes_a_left_boundary_and_its_reader_answers_at_once":
        "an answer within 0.5 s",
    "test_claude_syncer_group.py::test_reads_coalesce_in_a_window_and_a_control_frame_is_never_held_behind_it":
        "control frames wake within 0.5 s",
    "test_engine_check.py::test_accepting_connections_or_headers_is_not_a_real_answer": "a refusal within 1 s",
    "test_engine_check.py::test_real_requests_answer_in_time_with_auth_and_record_latency": "a real request's latency",
    "test_engine_deadline.py": "deadline windows (2-8 s) against a real daemon stand-in",
    "test_memory_cap_native.py": "real runtimes in a disposable systemd namespace",
    "test_neon_close_race.py": "real-process proof: real Neon seats on a scratch host (opt-in, marked slow)",
    "test_observer_budget_real.py": "real-process proofs; a 0.3-2.5 s cleanup window",
    "test_oc_allocator_price.py::test_sweep_efficiency_and_hundred_rows_within_five_seconds":
        "performance budget: 5 s",
    "test_oc_cached_reads.py::test_a_bounded_run_returns_raises_or_times_out_without_waiting_for_the_work":
        "returns within 1 s",
    "test_oc_fork_packet.py::test_begin_returns_unavailable_at_deadline_plus_two": "a 2.0-2.55 s window",
    "test_oc_fork_packet.py::test_subprocess_at_deadline_is_killed": "a 0.33-0.9 s window",
    "test_oc_history_concurrency.py::test_busy_publication_lock_has_a_bounded_prune_wait": "a bounded wait within 2 s",
    "test_oc_payload_proxy.py::test_go_refusal_stops_at_the_time_budget_then_passes_with_should_retry_false":
        "a relayed refusal within 2 s",
    "test_oc_quick_reconnect_real.py": "real-process proof (a throwaway OpenCode server)",
    "test_oc_view_run.py::test_detachment_real_pipe_draining_parent_does_not_wait_for_child": "returns within 1 s",
    "test_root_search_guard.py::test_a_long_argument_is_judged_in_linear_time": "performance budget: 0.5 s",
}


# The live engine store guard (the 12-12 incident, [ap:JI5TJ6]: a test world opened the live store because
# OC_ENGINE_DIR was unset). CPython raises the audit event "sqlite3.connect" for every SQLite connection a process
# opens, so one audit hook sees Store.open(), Store.reader() and any ad-hoc connect alike, before SQLite touches the
# file. A connection naming the live store is refused (LiveEngineStoreRefused) and recorded, and the test that made it
# fails at teardown even when the code under test swallowed the refusal. The guard refuses; it never redirects a path.
_LIVE_ENGINE_STORE: Path | None = None   # engine.store._canonical_live_path(), read once when pytest configures
_LIVE_ENGINE_STORE_OPENS: list[tuple[str, str]] = []   # (the test, the refused path) until that test's teardown


class LiveEngineStoreRefused(RuntimeError):
    """A test process tried to open the live engine store."""


def _sqlite_file(database) -> Path | None:
    """The file a ``sqlite3.connect(database, …)`` names (a path, bytes, a path-like or a ``file:`` URI), resolved;
    None for an in-memory or temporary database."""
    if isinstance(database, os.PathLike):
        database = os.fspath(database)
    if isinstance(database, bytes):
        database = os.fsdecode(database)
    if not isinstance(database, str) or database in ("", ":memory:"):
        return None
    if database.startswith("file:"):
        parts = urllib.parse.urlsplit(database)
        database = urllib.parse.unquote(parts.path)
        if database in ("", ":memory:") or "mode=memory" in parts.query:
            return None
    try:
        return Path(database).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return Path(database).expanduser().absolute()


# @beacon[
#   id=oc-conftest@_refuse_live_engine_store,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Process-wide CPython sqlite3.connect audit hook installed once by pytest_configure: normalizes path, bytes, PathLike, or file URI targets via _sqlite_file, records any open of the OS account's canonical live engine.sqlite3 in _LIVE_ENGINE_STORE_OPENS, and raises LiveEngineStoreRefused before SQLite opens it so _no_live_engine_store_open or pytest_sessionfinish fails the test or run even if swallowed. Refuses, never redirects.,
# ]
def _refuse_live_engine_store(event, args):
    """The audit hook: refuse and record a connection to the live engine store; every other event passes."""
    if event != "sqlite3.connect" or _LIVE_ENGINE_STORE is None:
        return
    target = _sqlite_file(args[0] if args else None)
    if target != _LIVE_ENGINE_STORE:
        return
    test = os.environ.get("PYTEST_CURRENT_TEST", "outside any test (collection or a session hook)")
    _LIVE_ENGINE_STORE_OPENS.append((test, str(target)))
    raise LiveEngineStoreRefused(f"live_engine_store_refused_in_test: {target} is the live engine store; a test opens "
                                 "only a store it created (the OC_ENGINE_DIR this conftest sets, or a private path)")


def _install_live_engine_store_guard() -> None:
    """Install the audit hook once per process (an audit hook cannot be removed), naming the live store as the store
    module names it."""
    global _LIVE_ENGINE_STORE
    if _LIVE_ENGINE_STORE is None:
        from engine.store import _canonical_live_path
        _LIVE_ENGINE_STORE = _canonical_live_path()
        sys.addaudithook(_refuse_live_engine_store)


def _fail_on_live_engine_store_opens(before: int) -> None:
    """Fail the current test if it recorded a refused open of the live engine store since ``before``; consumes them."""
    refused = _LIVE_ENGINE_STORE_OPENS[before:]
    del _LIVE_ENGINE_STORE_OPENS[before:]
    if refused:
        pytest.fail(f"{refused[0][0]} tried to open the live engine store {refused[0][1]} ({len(refused)} time(s)): "
                    "a test opens only a store it created (OC_ENGINE_DIR or a private path)", pytrace=False)


_ACTIVE_IMPORT_GUARDS: dict[str, list] = {}


class _GuardingLoader:
    """Thin loader proxy that applies active test guards immediately after real module execution."""

    def __init__(self, loader, fullname: str):
        self._loader = loader
        self._fullname = fullname

    def create_module(self, spec):
        create = getattr(self._loader, "create_module", None)
        return create(spec) if create is not None else None

    def exec_module(self, module):
        module.__loader__ = self._loader
        if getattr(module, "__spec__", None) is not None:
            module.__spec__.loader = self._loader
        self._loader.exec_module(module)
        for apply in list(_ACTIVE_IMPORT_GUARDS.get(self._fullname, ())):
            apply(module)

    def __getattr__(self, name):
        return getattr(self._loader, name)


class _ModuleImportGuard(MetaPathFinder):
    """sys.meta_path finder that wraps only modules with active per-test import guards."""

    def find_spec(self, fullname, path, target=None):
        if not _ACTIVE_IMPORT_GUARDS.get(fullname):
            return None
        for finder in list(sys.meta_path):
            if isinstance(finder, _ModuleImportGuard):
                continue
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is not None:
                if spec.loader is not None and hasattr(spec.loader, "exec_module"):
                    spec.loader = _GuardingLoader(spec.loader, fullname)
                return spec
        return None


def _install_module_import_guard() -> None:
    """Ensure exactly one _ModuleImportGuard sits at sys.meta_path[0]."""
    if sys.meta_path and isinstance(sys.meta_path[0], _ModuleImportGuard):
        if not any(isinstance(finder, _ModuleImportGuard) for finder in sys.meta_path[1:]):
            return
    existing = next((finder for finder in sys.meta_path if isinstance(finder, _ModuleImportGuard)), None)
    sys.meta_path[:] = [finder for finder in sys.meta_path if not isinstance(finder, _ModuleImportGuard)]
    sys.meta_path.insert(0, existing or _ModuleImportGuard())


# @beacon[
#   id=oc-conftest@_guard_module_on_import,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Per-test context manager registering an attribute-patch callback in _ACTIVE_IMPORT_GUARDS for fullname: installs _ModuleImportGuard at sys.meta_path[0], applies immediately inside try when fullname is already in sys.modules or via _GuardingLoader.exec_module before import/from-import/reload returns with zero error suppression, and unregisters by identity in finally even if immediate apply raises.,
# ]
@contextlib.contextmanager
def _guard_module_on_import(fullname: str, apply):
    """Apply ``apply(mod)`` immediately if ``fullname`` is loaded, and on any subsequent import or reload in scope."""
    _install_module_import_guard()
    _ACTIVE_IMPORT_GUARDS.setdefault(fullname, []).append(apply)
    try:
        mod = sys.modules.get(fullname)
        if mod is not None:
            apply(mod)
        yield
    finally:
        callbacks = _ACTIVE_IMPORT_GUARDS.get(fullname)
        if callbacks is not None:
            for index in range(len(callbacks) - 1, -1, -1):
                if callbacks[index] is apply:
                    del callbacks[index]
                    break
            if not callbacks:
                _ACTIVE_IMPORT_GUARDS.pop(fullname, None)


# @beacon[
#   id=oc-conftest@pytest_configure,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Pytest configuration entry point: installs the irremovable sqlite3.connect live-engine-store audit hook once via _install_live_engine_store_guard against engine.store._canonical_live_path() and installs _ModuleImportGuard at sys.meta_path[0] via _install_module_import_guard, registers the exclusive and slow markers, and isolates each pytest-xdist worker's TMPDIR and tempfile.tempdir beneath the runner's temp root.,
# ]
def pytest_configure(config):
    """Register the `exclusive` marker; give each xdist worker its own TMPDIR beneath the runner's private one, so a
    fixed name under tempfile.gettempdir() (a lock, a staged file) is never shared between workers. Install the live
    engine store guard and the bounded on-import guard."""
    _install_live_engine_store_guard()
    _install_module_import_guard()
    config.addinivalue_line("markers", "exclusive: runs alone after the parallel pass of run_tests.sh --parallel N")
    config.addinivalue_line("markers", "slow: a long real-runtime proof, opt-in by its own environment switch; "
                                       "`-m 'not slow'` leaves it out")
    worker, base = os.environ.get("PYTEST_XDIST_WORKER"), os.environ.get("TMPDIR")
    if worker and base:
        own = Path(base) / worker
        own.mkdir(exist_ok=True)
        os.environ["TMPDIR"] = str(own)
        tempfile.tempdir = None


# @beacon[
#   id=oc-conftest@pytest_collection_modifyitems,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=tryfirst collection hook that applies pytest.mark.exclusive to every collected item matching EXCLUSIVE by relative filename or filename::function before -m filtering, keeping timing, performance-budget, and real-process proofs out of run_tests.sh --parallel pass 1.,
# ]
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Mark `exclusive` every test that EXCLUSIVE names by file or by function, before `-m` selects (hence tryfirst)."""
    here = Path(__file__).parent
    for item in items:
        try:
            name = Path(item.path).relative_to(here).as_posix()
        except ValueError:
            continue
        function = item.nodeid.split("::", 1)[-1].split("[", 1)[0]
        if name in EXCLUSIVE or f"{name}::{function}" in EXCLUSIVE:
            item.add_marker(pytest.mark.exclusive)


def _inert_card_done(program):
    return None


# @beacon[
#   id=oc-conftest@_no_live_card_queue_child,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse detached-spawn guard: registers _guard_module_on_import("oc_allocator_queue", ...) to replace card_done with _inert_card_done on import or reload so quick-card writes never spawn detached oc.sh allocator_queue remove children without eagerly importing oc_allocator_queue.,
# ]
@pytest.fixture(autouse=True)
def _no_live_card_queue_child(monkeypatch):
    """A done card must never start the real detached queue writer from an offline test."""
    with _guard_module_on_import(
        "oc_allocator_queue",
        lambda mod: monkeypatch.setattr(mod, "card_done", _inert_card_done),
    ):
        yield


@pytest.fixture(autouse=True)
def _private_stream_native_root(tmp_path, monkeypatch):
    """Keep native facts private per test, including runs with an explicit native-root override."""
    monkeypatch.setenv("OC_STREAM_NATIVE_ROOT", str(tmp_path / "stream-native"))


@pytest.fixture(autouse=True)
def _private_memory_state_dir(tmp_path, monkeypatch):
    """Keep memory state private per test; a test can set its own directory after this default."""
    monkeypatch.setenv("OC_MEMORY_STATE_DIR", str(tmp_path / "memory-state"))


# @beacon[
#   id=oc-conftest@_scratch_history_settings,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse History and Manager Library isolation: eagerly imports oc_history_settings, writes a per-test JSON config in a separate tmp_path_factory folder pointing library_dir, lock_dir, archive_path, and export_dir under tmp_path, sets OC_SESSION_HISTORY_CONFIG, and patches DEFAULTS for library_dir and lock_dir.,
# ]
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


# @beacon[
#   id=oc-conftest@_no_live_claude_host,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse Claude host daemon guard: points OC_CLAUDE_HOST_SOCKET at a session-private nonexistent socket path from _no_claude_host_socket and clears OC_CLAUDE_BACKEND so tests never reach the live Claude headless host.,
# ]
@pytest.fixture(autouse=True)
def _no_live_claude_host(_no_claude_host_socket, monkeypatch):
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", _no_claude_host_socket)
    monkeypatch.delenv("OC_CLAUDE_BACKEND", raising=False)


def _clear_caller_session_env(monkeypatch):
    """Clear every inherited name the child rule drops, so no test inherits a caller session's identity.

    The names are the inventory's answer (:func:`service_env.child_environment`): every runtime's prefixes and
    ``env`` session entries — a Claude, an Antigravity or an OpenCode caller's alike — so a new session marker needs
    no change here.
    """
    import service_env
    for name in service_env.child_environment(os.environ)[1]:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_live_doorbell_registry(tmp_path, monkeypatch):
    """No test may read the calling session's identity or write the live doorbell registry (oc_doorbell): a test run
    from a Manager's own shell would otherwise register (or close) that Manager's doorbells."""
    _clear_caller_session_env(monkeypatch)
    monkeypatch.setenv("OC_DOORBELL_DIR", str(tmp_path / "doorbells"))


# @beacon[
#   id=oc-conftest@_private_standing_agent_state,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse standing-agent state isolation: eagerly imports oc_allocator_agent to redirect its STATE_DIR into tmp_path/allocator-agent and registers _guard_module_on_import("oc_inbox_agent", ...) to redirect oc_inbox_agent.STATE_DIR into tmp_path/inbox-agent on import or reload.,
# ]
@pytest.fixture(autouse=True)
def _private_standing_agent_state(tmp_path, monkeypatch):
    """Steering and status tests read and write only private inbox and allocator registrations."""
    import oc_allocator_agent
    monkeypatch.setattr(oc_allocator_agent, "STATE_DIR", tmp_path / "allocator-agent")
    with _guard_module_on_import(
        "oc_inbox_agent",
        lambda mod: monkeypatch.setattr(mod, "STATE_DIR", tmp_path / "inbox-agent"),
    ):
        yield


# @beacon[
#   id=oc-conftest@_private_engine_store,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse engine store, send-refusal, and inbox _SEATS guard: unconditionally points OC_ENGINE_DIR at tmp_path/engine, clears OC_STANDING_ROLES, and sets OC_ENGINE_SENDS=off so Door refuses live sends and host lifecycle calls; registers _guard_module_on_import("oc_inbox_agent", ...) to swap oc_inbox_agent._SEATS to a per-test dict and closes every opened store and clears the dict in baseline plain teardown to prevent FD exhaustion past select()'s 1023 limit.,
# ]
@pytest.fixture(autouse=True)
def _private_engine_store(tmp_path, monkeypatch):
    """No test may open the live engine store or read another declarations file: Store.open() finds its folder here
    (scripts/engine/store.py, OC_ENGINE_DIR), and the standing roles are the shipped ones unless a test says otherwise.

    The store is the test's own, so the inbox's Seats on it (oc_inbox_agent.seats(), kept one per store path for the
    life of a process) are too: they are closed when the test ends, whichever thread opened them (oc_managers reads the
    inbox through asyncio.to_thread; any thread may use or close an engine store). Kept, every such test would leave its
    store open (three descriptors: the file, -wal and -shm) to the end of the run; a long run passes descriptor 1023,
    and select() refuses a socket numbered above it (the payload proxy's tests then fail, spin and hang)."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")   # a Door built without fakes refuses: no test reaches a live session
    opened: dict = {}
    with _guard_module_on_import(
        "oc_inbox_agent",
        lambda mod: monkeypatch.setattr(mod, "_SEATS", opened),
    ):
        try:
            yield
        finally:
            for seats in opened.values():
                seats.store.close()
            opened.clear()


# @beacon[
#   id=oc-conftest@_no_live_engine_store_open,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse teardown companion to _refuse_live_engine_store: snapshots _LIVE_ENGINE_STORE_OPENS length before each test and consumes new entries via _fail_on_live_engine_store_opens at teardown, failing the test even when code under test swallowed LiveEngineStoreRefused.,
# ]
@pytest.fixture(autouse=True)
def _no_live_engine_store_open():
    """A test that tried to open the live engine store fails, even if what it ran swallowed the refusal."""
    before = len(_LIVE_ENGINE_STORE_OPENS)
    yield
    _fail_on_live_engine_store_opens(before)


# @beacon[
#   id=oc-conftest@pytest_sessionfinish,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Session-exit backstop for _refuse_live_engine_store: if any live engine.sqlite3 open was refused outside a test (during collection or a session hook) and remains in _LIVE_ENGINE_STORE_OPENS, prints it to stderr and sets session.exitstatus to TESTS_FAILED.,
# ]
def pytest_sessionfinish(session, exitstatus):
    """A refused open outside any test (collection, a session hook) fails the run as well."""
    if _LIVE_ENGINE_STORE_OPENS:
        sys.stderr.write(f"\nconftest: refused opens of the live engine store outside a test: "
                         f"{_LIVE_ENGINE_STORE_OPENS}\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def _private_allocator_state(tmp_path, monkeypatch):
    """No test may read or write the live allocator state folder (oc_allocator_compile.state_dir): a live read a test
    fakes would otherwise be kept there as the last reading of a program's line or the ladders page
    (oc_seat_posture's last-read copies); a test that needs its own folder sets OC_ALLOCATOR_STATE again."""
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "allocator-state"))


@pytest.fixture(autouse=True)
def _no_live_seat_posture(monkeypatch):
    """No quick launch under test reads the live allocator posture or ladders (oc_seat_posture); its own tests opt in."""
    monkeypatch.setenv("OC_SEAT_POSTURE", "off")


@pytest.fixture(autouse=True)
def _no_live_crunch_policy(monkeypatch):
    """No launch under test reads the published crunch file (config/claude-crunch.json through claude_crunch): every
    seat is the ladders page's and the built-in defaults' unless a test injects its own policy."""
    import claude_crunch
    monkeypatch.setattr(claude_crunch, "_read", lambda: {})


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


def _workflowy_fixture_url():
    url = os.environ.get("WORKFLOWY_MCP_URL")
    if not url:
        raise RuntimeError("tests never reach the live Workflowy daemon: set WORKFLOWY_MCP_URL to a fixture")
    return url


# @beacon[
#   id=oc-conftest@_no_live_workflowy_daemon,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse Workflowy daemon guard: registers _guard_module_on_import on both "oc_view" and "oc_common" (because oc_common binds _mcp_url directly from oc_view) to patch _mcp_url to _workflowy_fixture_url, requiring WORKFLOWY_MCP_URL or raising RuntimeError immediately before dialing the live daemon without eagerly importing either module.,
# ]
@pytest.fixture(autouse=True)
def _no_live_workflowy_daemon(monkeypatch):
    """The default Workflowy clients find the LIVE daemon by themselves (the broker token file, OpenCode's MCP config);
    the host's stdlib publisher can now use them. A test reaches only the daemon it names in WORKFLOWY_MCP_URL (or by
    patching _mcp_url); anything else fails at once, before a connection: never a live read or write, never a hang."""
    with (
        _guard_module_on_import("oc_view", lambda mod: monkeypatch.setattr(mod, "_mcp_url", _workflowy_fixture_url)),
        _guard_module_on_import("oc_common", lambda mod: monkeypatch.setattr(mod, "_mcp_url", _workflowy_fixture_url)),
    ):
        yield


# @beacon[
#   id=oc-conftest@_no_live_conductor_resolution,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse live-resolver guard: registers _guard_module_on_import("claude_headless.observer_recovery", ...) to replace async resolve_current_conductor with a RuntimeError refusal on import or reload so tests never query live Workflowy or OpenCode for a current Conductor without eagerly importing observer_recovery.,
# ]
@pytest.fixture(autouse=True)
def _no_live_conductor_resolution(monkeypatch):
    """The host's default current-Conductor resolver reads live Workflowy and OpenCode (a post-switch Conductor
    notice, a report's route). Tests inject their own; one that reaches the default here fails as unresolved."""
    async def refuse(program):
        raise RuntimeError("tests inject the current-Conductor resolver; the live one is never called")
    with _guard_module_on_import(
        "claude_headless.observer_recovery",
        lambda mod: monkeypatch.setattr(mod, "resolve_current_conductor", refuse),
    ):
        yield


# @beacon[
#   id=oc-conftest@_no_live_switchboard_verb,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse switchboard subprocess guard: eagerly imports oc_switchboard and installs a RuntimeError refusal on VERB so oc_switchboard.run_verb never spawns bash oc.sh switchboard onto the live engine store.,
# ]
@pytest.fixture(autouse=True)
def _no_live_switchboard_verb(monkeypatch):
    """An outside script reaches the engine store only through ``oc_switchboard.run_verb``: a child ``oc.sh
    switchboard`` that opens the live store and reads live Meta and Workflowy. Tests refuse it at once unless they
    install their own ``oc_switchboard.VERB`` (an in-process verb on their own board)."""
    import oc_switchboard
    def refuse(argv):
        raise RuntimeError(f"tests install their own oc_switchboard.VERB; the live verb is never run: {argv}")
    monkeypatch.setattr(oc_switchboard, "VERB", refuse)


@pytest.fixture(autouse=True)
def _private_base_warm_dir(tmp_path, monkeypatch):
    """No test reads or writes the live base-warmth folder (oc_base_warm.state_root): wait and fork claims are
    private per test unless the test names its own root."""
    monkeypatch.setenv("OC_BASE_WARM_DIR", str(tmp_path / "base-warm"))


# @beacon[
#   id=oc-conftest@_no_live_meter_wake,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Autouse meter-wake spawn guard: eagerly imports oc_usage_wake, redirects WAKE_DIR to tmp_path/meter-wake, and replaces _SPAWN with a no-op so stale meter readings never start detached wake children.,
# ]
@pytest.fixture(autouse=True)
def _no_live_meter_wake(tmp_path, monkeypatch):
    """A stale meter's reading starts a detached wake (a model call through the live OpenCode, a systemd unit, a
    native Claude renewal). Tests keep its claims private and its default detached start inert; a test of the
    wake itself injects its own spawn or runs the hook directly."""
    import oc_usage_wake
    monkeypatch.setattr(oc_usage_wake, "WAKE_DIR", tmp_path / "meter-wake")
    monkeypatch.setattr(oc_usage_wake, "_SPAWN", lambda *args, **kwargs: None)
