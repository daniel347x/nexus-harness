"""Real-boundary acceptance tests for bounded fixture isolation in scripts/conftest.py (Unit 2 checkpoint 2o).

Runs under ordinary scripts/conftest.py using private tmp_path and Store.memory() only:
zero live stores, zero live hosts, zero live Workflowy daemons, zero fake production modules,
and zero swallowed import errors.
"""
import asyncio
import importlib
import os
from pathlib import Path
import shutil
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
import oc_backend
import oc_usage_neon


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
    stand_in_files = {p.name for p in stand_in.parent.iterdir()}
    assert "engine.sqlite3" in stand_in_files
    assert stand_in_files <= {"engine.sqlite3", "engine.sqlite3.maintenance.lock"}
    assert not any(name.endswith(("-wal", "-shm")) for name in stand_in_files)

    swallowed_before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    try:
        sqlite3.connect(stand_in)
    except conftest.LiveEngineStoreRefused:
        pass
    with pytest.raises(pytest.fail.Exception, match="tried to open the live engine store"):
        conftest._fail_on_live_engine_store_opens(swallowed_before)
    assert conftest._LIVE_ENGINE_STORE_OPENS[swallowed_before:] == []

    with stores.Store.open(tmp_path / "private" / "engine.sqlite3", create=True) as private_store:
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


def test_live_engine_calls_refused_for_host_neon_and_conductor(tmp_path, _no_claude_host_socket):
    from claude_headless import antigravity, census

    assert oc_backend.host_socket() == Path(_no_claude_host_socket)
    assert "OC_CLAUDE_BACKEND" not in os.environ

    with pytest.raises(RuntimeError, match="Native quota is offline in tests"):
        oc_usage_neon._native_command()
    live_login = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    assert census.neon_login_path().is_relative_to(tmp_path)
    assert census.neon_login_path() != live_login
    assert not census.neon_login_path().exists()
    assert antigravity.login_account() == {
        "identity": None,
        "status": "not known",
        "reason": "login_file_missing",
    }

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
    assert "oc_common" not in conftest._ACTIVE_IMPORT_GUARDS
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_archive_cut", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_export", ())) == 1
    assert "oc_inbox_agent" not in conftest._ACTIVE_IMPORT_GUARDS
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("workflowy_endpoint", ())) == 1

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

    assert os.environ["OC_ENGINE_DIR"] == str(tmp_path / "engine")
    assert "OC_STANDING_ROLES" not in os.environ
    assert os.environ["OC_ENGINE_SENDS"] == "off"

    endpoint_cb = conftest._ACTIVE_IMPORT_GUARDS["workflowy_endpoint"][0]
    standin_endpoint = types.SimpleNamespace(DEFAULT_OPENCODE_CONFIG=tmp_path / "live-opencode.json")
    endpoint_cb(standin_endpoint)
    assert standin_endpoint.DEFAULT_OPENCODE_CONFIG == tmp_path / "no-workflowy" / "opencode.json"
    with pytest.raises(AttributeError):
        endpoint_cb(types.SimpleNamespace())

    probe_file = tmp_path / "test_teardown_lifecycle_probe.py"
    probe_file.write_text(
        textwrap.dedent(
            """\
            import os
            from pathlib import Path
            import types

            import pytest

            import conftest


            @pytest.fixture(scope="module")
            def teardown_observer():
                state = {}
                yield state
                assert state["standin_cut"].DEFAULT_LEDGER_PATH is state["orig_ledger_path"]
                assert state["standin_export"].DEFAULT_SETTINGS_PATH is state["orig_export_settings"]
                assert state["standin_export"].DEFAULT_STATUS_PATH is state["orig_export_status"]
                assert state["standin_endpoint"].DEFAULT_OPENCODE_CONFIG is state["orig_endpoint_cfg"]
                assert conftest._ACTIVE_IMPORT_GUARDS == {}


            def test_real_fixture_teardown_closes_stores_and_restores_standins(teardown_observer):
                assert Path(conftest.__file__).resolve() == Path(os.environ["PYTHONPATH"]).resolve() / "conftest.py"

                orig_ledger_path = object()
                orig_export_settings = object()
                orig_export_status = object()
                orig_endpoint_cfg = object()

                standin_cut = types.SimpleNamespace(DEFAULT_LEDGER_PATH=orig_ledger_path)
                standin_export = types.SimpleNamespace(
                    DEFAULT_SETTINGS_PATH=orig_export_settings,
                    DEFAULT_STATUS_PATH=orig_export_status,
                )
                standin_endpoint = types.SimpleNamespace(DEFAULT_OPENCODE_CONFIG=orig_endpoint_cfg)

                conftest._ACTIVE_IMPORT_GUARDS["oc_archive_cut"][0](standin_cut)
                conftest._ACTIVE_IMPORT_GUARDS["oc_export"][0](standin_export)
                conftest._ACTIVE_IMPORT_GUARDS["workflowy_endpoint"][0](standin_endpoint)

                teardown_observer.update(
                    standin_cut=standin_cut,
                    standin_export=standin_export,
                    standin_endpoint=standin_endpoint,
                    orig_ledger_path=orig_ledger_path,
                    orig_export_settings=orig_export_settings,
                    orig_export_status=orig_export_status,
                    orig_endpoint_cfg=orig_endpoint_cfg,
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
    assert "oc_common" not in conftest._ACTIVE_IMPORT_GUARDS
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_archive_cut", ())) == 1
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_export", ())) == 1
    assert "oc_inbox_agent" not in conftest._ACTIVE_IMPORT_GUARDS
    assert len(conftest._ACTIVE_IMPORT_GUARDS.get("workflowy_endpoint", ())) == 1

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
                assert "oc_common" not in conftest._ACTIVE_IMPORT_GUARDS
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_archive_cut", ())) == 1
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("oc_export", ())) == 1
                assert "oc_inbox_agent" not in conftest._ACTIVE_IMPORT_GUARDS
                assert len(conftest._ACTIVE_IMPORT_GUARDS.get("workflowy_endpoint", ())) == 1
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


def test_retired_base_warm_dir_and_frontdoor_are_absent():
    assert "OC_BASE_WARM_DIR" not in os.environ
    assert not hasattr(conftest, "_private_base_warm_dir")
    assert "OC_BASE_WARM_DIR" not in Path(conftest.__file__).read_text(encoding="utf-8")
    assert not (Path(__file__).resolve().parent / "claude_headless" / "frontdoor.py").exists()
    assert "test_claude_frontdoor_door.py" not in conftest.EXCLUSIVE


def test_clear_caller_session_env_strips_inherited_runtime_vars(tmp_path):
    probe_file = tmp_path / "test_caller_env_probe.py"
    probe_file.write_text(
        textwrap.dedent(
            """\
            import os


            def test_caller_session_env_is_cleared():
                for name in (
                    "CLAUDE_CODE_SESSION_ID",
                    "CC_CONTEXT_EXECUTION_ID",
                    "OPENCODE_SESSION_ID",
                    "AGY_EXECUTION_ID",
                ):
                    assert name not in os.environ, f"{name} leaked into test environment"
                assert os.environ.get("OC_CONFTEST_UNRELATED_SENTINEL") == "kept"
            """
        ),
        encoding="utf-8",
    )
    env = _clean_pytest_subprocess_env()
    env.update(
        {
            "CLAUDE_CODE_SESSION_ID": "cc-caller-leak",
            "CC_CONTEXT_EXECUTION_ID": "cc-caller-leak",
            "OPENCODE_SESSION_ID": "ses_caller_leak",
            "AGY_EXECUTION_ID": "agy-caller-leak",
            "OC_CONFTEST_UNRELATED_SENTINEL": "kept",
        }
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
            f"--basetemp={tmp_path / 'caller-env-basetemp'}",
            str(probe_file),
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"caller-env subprocess failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_sudo_and_systemctl_resolve_to_conftest_guard_not_host_bins(request):
    sudo = shutil.which("sudo")
    systemctl = shutil.which("systemctl")
    assert sudo is not None and systemctl is not None
    assert Path(sudo).resolve() != Path("/usr/bin/sudo").resolve(), sudo
    assert Path(systemctl).resolve() != Path("/usr/bin/systemctl").resolve(), systemctl
    guard_dir = request.getfixturevalue("_no_live_sudo_or_systemctl_bin")
    assert Path(sudo) == guard_dir / "sudo"
    assert Path(systemctl) == guard_dir / "systemctl"


def test_conftest_refuses_unstubbed_sudo_and_systemctl_in_python_and_child_shells_without_reaching_host(tmp_path):
    fake_host_bin = tmp_path / "fake-host-bin"
    fake_host_bin.mkdir()
    escape_log = tmp_path / "escape.log"
    for tool in ("sudo", "systemctl"):
        standin = fake_host_bin / tool
        standin.write_text(
            "#!/bin/sh\n"
            f'printf \'{tool} %s\\n\' "$*" >> "$FAKE_HOST_ESCAPE_LOG"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        standin.chmod(0o755)

    probe_file = tmp_path / "test_sudo_systemctl_guard_probe.py"
    probe_file.write_text(
        textwrap.dedent(
            r"""
            import os
            from pathlib import Path
            import subprocess


            def test_guard_refuses_unstubbed_and_allows_test_owned_stubs(tmp_path):
                r_bash_sudo = subprocess.run(
                    ["bash", "-c", "sudo -n systemctl stop oc-manager-app.service"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                r_bash_systemctl = subprocess.run(
                    ["bash", "-c", "systemctl stop oc-manager-app.service"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                r_py_sudo = subprocess.run(
                    ["sudo", "-n", "true"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                r_py_systemctl = subprocess.run(
                    ["systemctl", "status", "oc-manager-app.service"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert r_bash_sudo.returncode == 126, (r_bash_sudo.returncode, r_bash_sudo.stdout, r_bash_sudo.stderr)
                assert "live_sudo_refused_in_test" in r_bash_sudo.stderr
                assert r_bash_systemctl.returncode == 126, (
                    r_bash_systemctl.returncode,
                    r_bash_systemctl.stdout,
                    r_bash_systemctl.stderr,
                )
                assert "live_systemctl_refused_in_test" in r_bash_systemctl.stderr
                assert r_py_sudo.returncode == 126, (r_py_sudo.returncode, r_py_sudo.stdout, r_py_sudo.stderr)
                assert "live_sudo_refused_in_test" in r_py_sudo.stderr
                assert r_py_systemctl.returncode == 126, (
                    r_py_systemctl.returncode,
                    r_py_systemctl.stdout,
                    r_py_systemctl.stderr,
                )
                assert "live_systemctl_refused_in_test" in r_py_systemctl.stderr

                # Test-owned systemctl stub ONLY (missing sudo, matching the test_diagnostic_log.py bug):
                # systemctl hits the test stub while sudo STILL fails closed with 126.
                only_ctl_bin = tmp_path / "only-systemctl-bin"
                only_ctl_bin.mkdir()
                only_ctl_log = tmp_path / "only-systemctl.calls"
                ctl_stub = only_ctl_bin / "systemctl"
                ctl_stub.write_text(
                    "#!/bin/sh\n"
                    'printf \'%s\\n\' "$*" >> "$ONLY_CTL_LOG"\n'
                    "exit 0\n",
                    encoding="utf-8",
                )
                ctl_stub.chmod(0o755)
                only_ctl_env = dict(
                    os.environ,
                    ONLY_CTL_LOG=str(only_ctl_log),
                    PATH=f"{only_ctl_bin}{os.pathsep}" + os.environ["PATH"],
                )
                hit_ctl = subprocess.run(
                    ["bash", "-c", "systemctl status oc-manager-app.service"],
                    env=only_ctl_env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert hit_ctl.returncode == 0, (hit_ctl.stdout, hit_ctl.stderr)
                assert only_ctl_log.read_text(encoding="utf-8").splitlines() == ["status oc-manager-app.service"]
                refused_sudo = subprocess.run(
                    ["bash", "-c", "sudo -n systemctl stop oc-manager-app.service"],
                    env=only_ctl_env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert refused_sudo.returncode == 126, (
                    refused_sudo.returncode,
                    refused_sudo.stdout,
                    refused_sudo.stderr,
                )
                assert "live_sudo_refused_in_test" in refused_sudo.stderr
                assert only_ctl_log.read_text(encoding="utf-8").splitlines() == ["status oc-manager-app.service"]

                # Test-owned sudo + systemctl pair overrides the guard cleanly.
                both_bin = tmp_path / "both-bin"
                both_bin.mkdir()
                both_sudo_log = tmp_path / "both-sudo.calls"
                both_ctl_log = tmp_path / "both-ctl.calls"
                both_sudo = both_bin / "sudo"
                both_sudo.write_text(
                    "#!/bin/sh\n"
                    'printf \'%s\\n\' "$*" >> "$BOTH_SUDO_LOG"\n'
                    'if [ "$1" = "-n" ] && [ "$2" = "systemctl" ]; then\n'
                    "  shift 2\n"
                    '  exec "$(dirname -- "$0")/systemctl" "$@"\n'
                    "fi\n"
                    "exit 98\n",
                    encoding="utf-8",
                )
                both_sudo.chmod(0o755)
                both_ctl = both_bin / "systemctl"
                both_ctl.write_text(
                    "#!/bin/sh\n"
                    'printf \'%s\\n\' "$*" >> "$BOTH_CTL_LOG"\n'
                    "exit 0\n",
                    encoding="utf-8",
                )
                both_ctl.chmod(0o755)
                both_env = dict(
                    os.environ,
                    BOTH_SUDO_LOG=str(both_sudo_log),
                    BOTH_CTL_LOG=str(both_ctl_log),
                    PATH=f"{both_bin}{os.pathsep}" + os.environ["PATH"],
                )
                ok_sudo = subprocess.run(
                    ["bash", "-c", "sudo -n systemctl stop oc-manager-app.service"],
                    env=both_env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                ok_ctl = subprocess.run(
                    ["bash", "-c", "systemctl status oc-manager-app.service"],
                    env=both_env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert ok_sudo.returncode == 0, (ok_sudo.stdout, ok_sudo.stderr)
                assert ok_ctl.returncode == 0, (ok_ctl.stdout, ok_ctl.stderr)
                assert both_sudo_log.read_text(encoding="utf-8").splitlines() == [
                    "-n systemctl stop oc-manager-app.service",
                ]
                assert both_ctl_log.read_text(encoding="utf-8").splitlines() == [
                    "stop oc-manager-app.service",
                    "status oc-manager-app.service",
                ]
                assert not Path(os.environ["FAKE_HOST_ESCAPE_LOG"]).exists()
            """
        ).lstrip("\n"),
        encoding="utf-8",
    )

    env = _clean_pytest_subprocess_env()
    env["FAKE_HOST_ESCAPE_LOG"] = str(escape_log)
    env["PATH"] = f"{fake_host_bin}{os.pathsep}" + env.get("PATH", "/usr/bin:/bin")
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
            f"--basetemp={tmp_path / 'sudo-systemctl-guard-basetemp'}",
            str(probe_file),
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    escaped = escape_log.read_text(encoding="utf-8") if escape_log.exists() else ""
    assert result.returncode == 0 and not escaped, (
        f"guard subprocess failed (rc={result.returncode}, escaped={escaped!r}):\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
