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
from claude_headless import observer_recovery
from engine import door as engine_door
from engine import store as stores
import oc_allocator_agent
import oc_backend
import oc_switchboard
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


def test_live_engine_sends_and_actuators_refused_against_memory_store():
    assert os.environ["OC_ENGINE_SENDS"] == "off"
    store = stores.Store.memory()
    try:
        door = engine_door.Door(store)
        for sid in ("cc-test", "ses_test", "agy-test"):
            adapter = door._adapter(sid)
            send_result = adapter.send(sid, "hi", message_id="m1", stamp=None, when="now")
            assert isinstance(send_result, engine_door.Native)
            assert send_result.state == "refused"
            assert "OC_ENGINE_SENDS=off" in send_result.detail

            prepared_result = adapter.send_prepared(sid, "hi", message_id="m1", when="now")
            assert isinstance(prepared_result, engine_door.Native)
            assert prepared_result.state == "refused"
            assert "OC_ENGINE_SENDS=off" in prepared_result.detail

        assert door.lifecycle_health() == {"error": "actuators_off"}
        assert engine_door._host_lifecycle("health")["code"] == "actuators_off"
    finally:
        store.close()


def test_live_spawn_guards_refuse_switchboard_and_isolate_meter_wake(tmp_path):
    with pytest.raises(RuntimeError, match=r"oc_switchboard\.VERB"):
        oc_switchboard.run_verb(["status"])

    assert oc_usage_wake.WAKE_DIR == tmp_path / "meter-wake"
    assert oc_usage_wake._SPAWN is not oc_usage_wake.spawn_detached
    assert oc_usage_wake._SPAWN(["false"]) is None


def test_live_engine_calls_refused_for_host_neon_and_conductor(tmp_path):
    assert oc_backend.host_socket() != oc_backend.DEFAULT_SOCKET
    assert "OC_CLAUDE_BACKEND" not in os.environ

    with pytest.raises(RuntimeError, match="Native quota is offline in tests"):
        oc_usage_neon._native_command()
    assert oc_usage_neon.NATIVE_STATE.is_relative_to(tmp_path)
    assert oc_usage_neon.HOST_DB.is_relative_to(tmp_path)
    assert Path(os.environ["OC_NEON_LOGIN_PATH"]).is_relative_to(tmp_path)

    with pytest.raises(RuntimeError):
        asyncio.run(observer_recovery.resolve_current_conductor("[ap:TEST00]"))

    assert oc_backend._quota_usage.__module__ == conftest.__name__
    assert Path(oc_backend._quota_usage.__code__.co_filename).resolve() == Path(conftest.__file__).resolve()
    assert oc_backend._quota_usage(None, 0) == {"ok": False}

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
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_allocator_queue", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_inbox_agent", ())) == 2
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_view", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_common", ())) == 1

    def fail_if_called(*args, **kwargs):
        raise AssertionError("sentinel must be replaced by conftest guard")

    queue_cb = conftest._ACTIVE_IMPORT_GUARDS["oc_allocator_queue"][0]
    standin_queue = types.SimpleNamespace(card_done=fail_if_called)
    queue_cb(standin_queue)
    assert standin_queue.card_done is not fail_if_called
    assert standin_queue.card_done("[ap:TEST00]") is None
    with pytest.raises(AttributeError):
        queue_cb(types.SimpleNamespace())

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

    for mod_name in ("oc_view", "oc_common"):
        wfy_cb = conftest._ACTIVE_IMPORT_GUARDS[mod_name][0]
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
                assert state["standin_queue"].card_done is state["orig_card_done"]
                assert state["standin_inbox"].STATE_DIR is state["orig_state_dir"]
                assert state["standin_inbox"]._SEATS is state["orig_seats"]
                assert state["standin_view"]._mcp_url is state["orig_view_url"]
                assert state["standin_common"]._mcp_url is state["orig_common_url"]
                assert conftest._ACTIVE_IMPORT_GUARDS == {}


            def test_real_fixture_teardown_closes_stores_and_restores_standins(teardown_observer):
                assert Path(conftest.__file__).resolve() == Path(os.environ["PYTHONPATH"]).resolve() / "conftest.py"

                orig_card_done = object()
                orig_state_dir = object()
                orig_seats = {"sentinel": object()}
                orig_view_url = object()
                orig_common_url = object()

                standin_queue = types.SimpleNamespace(card_done=orig_card_done)
                standin_inbox = types.SimpleNamespace(STATE_DIR=orig_state_dir, _SEATS=orig_seats)
                standin_view = types.SimpleNamespace(_mcp_url=orig_view_url)
                standin_common = types.SimpleNamespace(_mcp_url=orig_common_url)

                conftest._ACTIVE_IMPORT_GUARDS["oc_allocator_queue"][0](standin_queue)
                for cb in list(conftest._ACTIVE_IMPORT_GUARDS["oc_inbox_agent"]):
                    cb(standin_inbox)
                conftest._ACTIVE_IMPORT_GUARDS["oc_view"][0](standin_view)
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
                    standin_queue=standin_queue,
                    standin_inbox=standin_inbox,
                    standin_view=standin_view,
                    standin_common=standin_common,
                    orig_card_done=orig_card_done,
                    orig_state_dir=orig_state_dir,
                    orig_seats=orig_seats,
                    orig_view_url=orig_view_url,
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
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_allocator_queue", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_inbox_agent", ())) == 2
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_view", ())) == 1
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
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_allocator_queue", ())) == 1
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_inbox_agent", ())) == 2
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_view", ())) == 1
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_common", ())) == 1
                for name in ("oc_allocator_queue", "oc_inbox_agent", "oc_view", "oc_common"):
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
