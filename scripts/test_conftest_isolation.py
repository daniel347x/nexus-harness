"""Real-boundary acceptance tests for bounded fixture isolation in scripts/conftest.py (Unit 2 checkpoint 2o).

Runs under ordinary scripts/conftest.py using private tmp_path and Store.memory() only:
zero live stores, zero live hosts, zero live Workflowy daemons, zero fake production modules,
and zero swallowed import errors.
"""
import asyncio
import importlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap
import types

import pytest

import conftest
from engine import store as stores
from engine.msg import worker as msg_worker
from claude_headless import client as claude_client
from claude_headless import host as claude_host
import oc_allocator_agent
import oc_backend
import oc_usage_neon
import oc_usage_wake


def _clean_pytest_subprocess_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "PYTEST_CURRENT_TEST" and not key.startswith("PYTEST_XDIST_")
    }
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def test_live_engine_store_openers_refused_and_private_dir_active(tmp_path, monkeypatch):
    assert conftest._LIVE_ENGINE_STORE == stores._canonical_live_path()
    assert stores.default_path() != stores._canonical_live_path()

    state = tmp_path / "state"
    stand_in = state / "opencode-companion" / "engine" / "engine.sqlite3"
    stand_in.parent.mkdir(parents=True)
    stand_in.touch()

    monkeypatch.delenv("OC_ENGINE_DIR")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setattr(conftest, "_LIVE_ENGINE_STORE", stand_in.resolve())
    assert stores.default_path() == stand_in

    before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    with pytest.raises(conftest.LiveEngineStoreRefused):
        stores.Store.reader()
    with pytest.raises(conftest.LiveEngineStoreRefused):
        stores.Store.open()
    with pytest.raises(conftest.LiveEngineStoreRefused):
        sqlite3.connect(stand_in)

    assert [path for _, path in conftest._LIVE_ENGINE_STORE_OPENS[before:]] == [str(stand_in.resolve())] * 3
    del conftest._LIVE_ENGINE_STORE_OPENS[before:]

    assert stand_in.stat().st_size == 0
    assert sorted(p.name for p in stand_in.parent.iterdir()) == ["engine.sqlite3"]

    swallowed_before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    try:
        sqlite3.connect(stand_in)
    except conftest.LiveEngineStoreRefused:
        pass
    with pytest.raises(pytest.fail.Exception, match="tried to open the live engine store"):
        conftest._fail_on_live_engine_store_opens(swallowed_before)
    assert conftest._LIVE_ENGINE_STORE_OPENS[swallowed_before:] == []

    with stores.Store.open(tmp_path / "private" / "engine.sqlite3") as private_store:
        assert private_store.read("SELECT 1")[0][0] == 1
    with stores.Store.memory() as memory_store:
        assert memory_store.read("SELECT 1")[0][0] == 1


def test_live_engine_sends_and_actuators_refused_against_memory_store(_no_claude_host_socket):
    assert os.environ["OC_ENGINE_SENDS"] == "off"
    private_socket = Path(_no_claude_host_socket)
    assert claude_host.SOCKET_PATH == private_socket
    assert oc_backend.host_socket() == private_socket
    assert not private_socket.exists()

    with stores.Store.memory() as store:
        assert store.read("SELECT 1")[0][0] == 1

    with pytest.raises(claude_client.HostNotSent):
        msg_worker._default_host_send("claude", {"execution_id": "cc-test", "generation": 1})
    with pytest.raises(claude_client.HostNotSent):
        msg_worker._default_host_send("antigravity", {"execution_id": "agy-test", "generation": 1})


def test_live_spawn_guards_isolate_meter_wake(tmp_path):
    assert oc_usage_wake.WAKE_DIR == tmp_path / "meter-wake"
    assert oc_usage_wake._SPAWN is not oc_usage_wake.spawn_detached
    assert oc_usage_wake._SPAWN(["false"]) is None


def test_live_engine_calls_refused_for_host_neon_and_conductor(tmp_path, _no_claude_host_socket):
    assert oc_backend.host_socket() == Path(_no_claude_host_socket)
    assert "OC_CLAUDE_BACKEND" not in os.environ

    with pytest.raises(RuntimeError, match="Native quota is offline in tests"):
        oc_usage_neon._native_command()
    assert oc_usage_neon.NATIVE_STATE.is_relative_to(tmp_path)
    assert Path(os.environ["OC_NEON_LOGIN_PATH"]).is_relative_to(tmp_path)

    with pytest.raises(oc_backend.SeatError):
        oc_backend.connect(wait=False)


def test_on_import_guard_patches_before_import_and_from_import_return_and_restores(tmp_path, monkeypatch):
    mod_name = "_conftest_standin_guard_probe_2o"
    (tmp_path / f"{mod_name}.py").write_text(
        textwrap.dedent(
            """\
            def live_op():
                raise AssertionError("live_op must be replaced before import returns")
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()

    mp = pytest.MonkeyPatch()
    mp_loaded = pytest.MonkeyPatch()
    mp_fail = pytest.MonkeyPatch()
    try:
        with conftest._guard_module_on_import(
            mod_name,
            lambda mod: mp.setattr(mod, "live_op", lambda: "guarded"),
        ):
            assert mod_name not in sys.modules
            namespace: dict = {}
            exec(f"from {mod_name} import live_op", namespace)
            assert namespace["live_op"]() == "guarded"

            loaded = sys.modules[mod_name]
            assert loaded.live_op() == "guarded"
            assert not isinstance(loaded.__loader__, conftest._GuardingLoader)
            assert loaded.__spec__ is not None
            assert not isinstance(loaded.__spec__.loader, conftest._GuardingLoader)

            reloaded = importlib.reload(loaded)
            assert reloaded is loaded
            assert reloaded.live_op() == "guarded"
            assert not isinstance(reloaded.__loader__, conftest._GuardingLoader)
            assert reloaded.__spec__ is not None
            assert not isinstance(reloaded.__spec__.loader, conftest._GuardingLoader)

        assert mod_name not in conftest._ACTIVE_IMPORT_GUARDS
        mp.undo()
        with pytest.raises(AssertionError, match="live_op must be replaced before import returns"):
            loaded.live_op()

        with conftest._guard_module_on_import(
            mod_name,
            lambda mod: mp_loaded.setattr(mod, "live_op", lambda: "already-loaded-guarded"),
        ):
            assert mod_name in sys.modules
            assert loaded.live_op() == "already-loaded-guarded"
        assert mod_name not in conftest._ACTIVE_IMPORT_GUARDS
        mp_loaded.undo()
        with pytest.raises(AssertionError, match="live_op must be replaced before import returns"):
            loaded.live_op()

        with pytest.raises(AttributeError):
            with conftest._guard_module_on_import(
                mod_name,
                lambda mod: mp_fail.setattr(mod, "missing_attr", "never"),
            ):
                pytest.fail("must not yield when immediate apply raises AttributeError")
        assert mod_name not in conftest._ACTIVE_IMPORT_GUARDS
    finally:
        mp_fail.undo()
        mp_loaded.undo()
        mp.undo()
        sys.modules.pop(mod_name, None)
        importlib.invalidate_caches()


def test_on_import_guard_propagates_real_import_errors_without_swallowing(tmp_path, monkeypatch):
    mod_name = "_conftest_broken_standin_probe_2o"
    missing_dep = "_definitely_missing_dep_2o_probe"
    (tmp_path / f"{mod_name}.py").write_text(f"import {missing_dep}\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()

    called = []
    try:
        with conftest._guard_module_on_import(mod_name, lambda mod: called.append(mod)):
            with pytest.raises(ModuleNotFoundError) as exc_info:
                importlib.import_module(mod_name)
            assert exc_info.value.name == missing_dep
            assert called == []
            assert mod_name not in sys.modules
        assert mod_name not in conftest._ACTIVE_IMPORT_GUARDS
    finally:
        sys.modules.pop(mod_name, None)
        importlib.invalidate_caches()


def test_real_converted_fixtures_enforce_guards_and_teardown_on_standins(tmp_path, monkeypatch):
    assert "oc_allocator_queue" not in conftest._ACTIVE_IMPORT_GUARDS
    assert "oc_view" not in conftest._ACTIVE_IMPORT_GUARDS
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_archive_cut", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_export", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_inbox_agent", ())) == 2
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("workflowy_endpoint", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_common", ())) == 1

    def fail_if_called(*args, **kwargs):
        raise AssertionError("sentinel must be replaced by conftest guard")

    cut_cb = conftest._ACTIVE_IMPORT_GUARDS["oc_archive_cut"][0]
    standin_cut = types.SimpleNamespace(DEFAULT_LEDGER_PATH=tmp_path / "live-cuts-sentinel.jsonl")
    cut_cb(standin_cut)
    assert standin_cut.DEFAULT_LEDGER_PATH == tmp_path / "archive" / "cuts.jsonl"
    with pytest.raises(AttributeError):
        cut_cb(types.SimpleNamespace())

    export_cb = conftest._ACTIVE_IMPORT_GUARDS["oc_export"][0]
    standin_export = types.SimpleNamespace(
        DEFAULT_SETTINGS_PATH=tmp_path / "live-export-settings.json",
        DEFAULT_STATUS_PATH=tmp_path / "live-export-status.json",
    )
    export_cb(standin_export)
    assert standin_export.DEFAULT_SETTINGS_PATH == tmp_path / "no-export" / "export.json"
    assert standin_export.DEFAULT_STATUS_PATH == tmp_path / "no-export" / "status.json"
    with pytest.raises(AttributeError):
        export_cb(types.SimpleNamespace())

    orig_seats = {"live": object()}
    standin_inbox = types.SimpleNamespace(STATE_DIR=tmp_path / "live-sentinel", _SEATS=orig_seats)
    inbox_cbs = list(conftest._ACTIVE_IMPORT_GUARDS["oc_inbox_agent"])
    for cb in inbox_cbs:
        cb(standin_inbox)
    assert standin_inbox.STATE_DIR == tmp_path / "inbox-agent"
    assert oc_allocator_agent.STATE_DIR == tmp_path / "allocator-agent"
    assert standin_inbox._SEATS is not orig_seats
    assert standin_inbox._SEATS == {}
    assert os.environ["OC_ENGINE_DIR"] == str(tmp_path / "engine")
    assert "OC_STANDING_ROLES" not in os.environ
    assert os.environ["OC_ENGINE_SENDS"] == "off"
    for cb in inbox_cbs:
        with pytest.raises(AttributeError):
            cb(types.SimpleNamespace())

    endpoint_cb = conftest._ACTIVE_IMPORT_GUARDS["workflowy_endpoint"][0]
    standin_endpoint = types.SimpleNamespace(DEFAULT_OPENCODE_CONFIG=tmp_path / "live-opencode.json")
    endpoint_cb(standin_endpoint)
    assert standin_endpoint.DEFAULT_OPENCODE_CONFIG == tmp_path / "no-workflowy" / "opencode.json"
    with pytest.raises(AttributeError):
        endpoint_cb(types.SimpleNamespace())

    wfy_cb = conftest._ACTIVE_IMPORT_GUARDS["oc_common"][0]
    standin = types.SimpleNamespace(_mcp_url=fail_if_called)
    wfy_cb(standin)
    assert standin._mcp_url is not fail_if_called
    monkeypatch.delenv("WORKFLOWY_MCP_URL", raising=False)
    with pytest.raises(RuntimeError, match="tests never reach the live Workflowy daemon"):
        standin._mcp_url()
    monkeypatch.setenv("WORKFLOWY_MCP_URL", "http://127.0.0.1:18766/mcp")
    assert standin._mcp_url() == "http://127.0.0.1:18766/mcp"
    monkeypatch.delenv("WORKFLOWY_MCP_URL", raising=False)
    with pytest.raises(AttributeError):
        wfy_cb(types.SimpleNamespace())

    probe_file = tmp_path / "test_teardown_lifecycle_probe.py"
    probe_file.write_text(
        textwrap.dedent(
            """\
            import os
            from pathlib import Path
            import sqlite3
            import types

            import pytest

            import conftest
            from engine.store import Store


            @pytest.fixture(scope="module")
            def teardown_observer():
                state = {}
                yield state
                with pytest.raises(sqlite3.ProgrammingError):
                    state["s1"].db.execute("SELECT 1")
                with pytest.raises(sqlite3.ProgrammingError):
                    state["s2"].db.execute("SELECT 1")
                assert state["opened_ref"] == {}
                assert state["standin_cut"].DEFAULT_LEDGER_PATH is state["orig_ledger_path"]
                assert state["standin_export"].DEFAULT_SETTINGS_PATH is state["orig_export_settings"]
                assert state["standin_export"].DEFAULT_STATUS_PATH is state["orig_export_status"]
                assert state["standin_inbox"].STATE_DIR is state["orig_state_dir"]
                assert state["standin_inbox"]._SEATS is state["orig_seats"]
                assert state["standin_endpoint"].DEFAULT_OPENCODE_CONFIG is state["orig_endpoint_cfg"]
                assert state["standin_common"]._mcp_url is state["orig_common_url"]
                assert conftest._ACTIVE_IMPORT_GUARDS == {}


            def test_real_fixture_teardown_closes_stores_and_restores_standins(teardown_observer):
                assert Path(conftest.__file__).resolve() == Path(os.environ["PYTHONPATH"]).resolve() / "conftest.py"

                orig_ledger_path = object()
                orig_export_settings = object()
                orig_export_status = object()
                orig_state_dir = object()
                orig_seats = {"sentinel": object()}
                orig_endpoint_cfg = object()
                orig_common_url = object()

                standin_cut = types.SimpleNamespace(DEFAULT_LEDGER_PATH=orig_ledger_path)
                standin_export = types.SimpleNamespace(
                    DEFAULT_SETTINGS_PATH=orig_export_settings,
                    DEFAULT_STATUS_PATH=orig_export_status,
                )
                standin_inbox = types.SimpleNamespace(STATE_DIR=orig_state_dir, _SEATS=orig_seats)
                standin_endpoint = types.SimpleNamespace(DEFAULT_OPENCODE_CONFIG=orig_endpoint_cfg)
                standin_common = types.SimpleNamespace(_mcp_url=orig_common_url)

                conftest._ACTIVE_IMPORT_GUARDS["oc_archive_cut"][0](standin_cut)
                conftest._ACTIVE_IMPORT_GUARDS["oc_export"][0](standin_export)
                for cb in list(conftest._ACTIVE_IMPORT_GUARDS["oc_inbox_agent"]):
                    cb(standin_inbox)
                conftest._ACTIVE_IMPORT_GUARDS["workflowy_endpoint"][0](standin_endpoint)
                conftest._ACTIVE_IMPORT_GUARDS["oc_common"][0](standin_common)

                s1 = Store.memory()
                s2 = Store.memory()
                assert s1.db.execute("SELECT 1").fetchone()[0] == 1
                assert s2.db.execute("SELECT 1").fetchone()[0] == 1
                standin_inbox._SEATS["p1"] = types.SimpleNamespace(store=s1)
                standin_inbox._SEATS["p2"] = types.SimpleNamespace(store=s2)

                teardown_observer.update(
                    s1=s1,
                    s2=s2,
                    opened_ref=standin_inbox._SEATS,
                    standin_cut=standin_cut,
                    standin_export=standin_export,
                    standin_inbox=standin_inbox,
                    standin_endpoint=standin_endpoint,
                    standin_common=standin_common,
                    orig_ledger_path=orig_ledger_path,
                    orig_export_settings=orig_export_settings,
                    orig_export_status=orig_export_status,
                    orig_state_dir=orig_state_dir,
                    orig_seats=orig_seats,
                    orig_endpoint_cfg=orig_endpoint_cfg,
                    orig_common_url=orig_common_url,
                )
            """
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "conftest",
            f"--basetemp={tmp_path / 'teardown-basetemp'}",
            str(probe_file),
        ],
        cwd=str(tmp_path),
        env=_clean_pytest_subprocess_env(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"teardown subprocess failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_guarded_modules_stay_unimported_when_unused_in_fresh_pytest_process(tmp_path):
    assert isinstance(sys.meta_path[0], conftest._ModuleImportGuard)
    assert "oc_allocator_queue" not in conftest._ACTIVE_IMPORT_GUARDS
    assert "oc_view" not in conftest._ACTIVE_IMPORT_GUARDS
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_archive_cut", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_export", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_inbox_agent", ())) == 2
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("workflowy_endpoint", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_common", ())) == 1

    probe_file = tmp_path / "test_unused_modules_probe.py"
    probe_file.write_text(
        textwrap.dedent(
            """\
            import os
            from pathlib import Path
            import sys

            import conftest


            def test_unused_guarded_modules_stay_absent_from_sys_modules():
                assert Path(conftest.__file__).resolve() == Path(os.environ["PYTHONPATH"]).resolve() / "conftest.py"
                assert isinstance(sys.meta_path[0], conftest._ModuleImportGuard)
                assert "oc_allocator_queue" not in conftest._ACTIVE_IMPORT_GUARDS
                assert "oc_view" not in conftest._ACTIVE_IMPORT_GUARDS
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_archive_cut", ())) == 1
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_export", ())) == 1
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_inbox_agent", ())) == 2
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("workflowy_endpoint", ())) == 1
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_common", ())) == 1
                for name in ("oc_allocator_queue", "oc_archive_cut", "oc_export", "oc_inbox_agent", "workflowy_endpoint", "oc_common"):
                    assert name not in sys.modules, f"{name} was eagerly imported"
            """
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "conftest",
            f"--basetemp={tmp_path / 'unused-basetemp'}",
            str(probe_file),
        ],
        cwd=str(tmp_path),
        env=_clean_pytest_subprocess_env(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"unused-module subprocess failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_private_archive_cut_ledger_isolates_default_path_under_tmp_path(tmp_path):
    """With no explicit ledger path, oc_archive_cut resolves DEFAULT_LEDGER_PATH strictly under tmp_path."""
    import oc_archive_cut

    expected = tmp_path / "archive" / "cuts.jsonl"
    live_default = Path.home() / ".local" / "state" / "opencode-companion" / "archive" / "cuts.jsonl"
    assert "OC_ARCHIVE_LEDGER" not in os.environ
    assert oc_archive_cut.DEFAULT_LEDGER_PATH == expected
    assert oc_archive_cut.ledger_path() == expected
    assert oc_archive_cut.ledger_path() != live_default
    assert oc_archive_cut.ledger_read() == []
    oc_archive_cut.ledger_append({"cut_id": "conftest-guard-proof"})
    assert expected.is_file()
    rows = oc_archive_cut.ledger_read()
    assert len(rows) == 1
    assert rows[0]["cut_id"] == "conftest-guard-proof"
    assert isinstance(rows[0].get("at"), str) and rows[0]["at"]
