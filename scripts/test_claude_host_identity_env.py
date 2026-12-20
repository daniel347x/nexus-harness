"""Unit 3 · Checkpoint 3a · U3-P6 identity environment & fail-closed service_env tests."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
from types import SimpleNamespace
import uuid

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import native_surface
import service_env
import workflowy_endpoint
from claude_headless import antigravity, host as host_mod, launch
from engine.identity import IdentityRefused, session_identity


@pytest.fixture(autouse=True)
def _stage_workflowy_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stage a private opencode.json + token file for workflowy_endpoint in tmp_path."""
    tok = tmp_path / "wf-broker-token"
    tok.write_text("test-bearer-token\n", encoding="utf-8")
    cfg = tmp_path / "wf-opencode.json"
    cfg.write_text(
        json.dumps(
            {
                "mcp": {
                    "servers": {
                        "workflowy": {
                            "url": "http://127.0.0.1:8766/mcp",
                            "headers": {"Authorization": f"Bearer {{file:{tok}}}"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg)


def _fake_account(tmp_path: Path) -> dict:
    cfg = tmp_path / "claude-acct"
    cfg.mkdir(exist_ok=True)
    return {
        "label": "test-monthly",
        "config_dir": str(cfg),
        "identity": "acct-test",
        "epoch": 1,
    }


def _valid_model() -> str:
    return launch.MAX_MODEL_FAMILIES[0]


def _valid_effort() -> str:
    return launch.EFFORT_LEVELS[0]


def test_generation_value_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both launch.build_launch(..., generation=...) and Host.launch emit CC_CONTEXT_GENERATION."""
    run_dir = tmp_path / "g000003"
    run_dir.mkdir()
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    sid = str(uuid.uuid4())
    account = _fake_account(tmp_path)
    base_env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "WORKFLOWY_MCP_BEARER": "test-bearer-token",
    }

    spec = launch.build_launch(
        run_dir,
        native_uuid=sid,
        cwd=str(cwd_dir),
        model=_valid_model(),
        effort=_valid_effort(),
        system_prompt="test prompt",
        environ=base_env,
        workflowy_url="http://127.0.0.1:8766/mcp",
        account=account,
        generation=3,
    )
    assert spec["env"]["CC_CONTEXT_GENERATION"] == "3"

    # Stored mcp.json stays byte-identical on its 3 env refs (no CC_CONTEXT_GENERATION added there).
    mcp_cfg = json.loads((run_dir / "mcp.json").read_text(encoding="utf-8"))
    assert set(mcp_cfg["mcpServers"]["context"]["env"]) == {
        "CC_CONTEXT_EXECUTION_ID",
        "CC_CONTEXT_BINDING",
        "CC_CONTEXT_HOST_SOCKET",
    }

    # Invalid generation values fail closed.
    for bad in (0, -2, True, False, "3"):
        with pytest.raises(ValueError, match="generation must be a positive integer"):
            launch.build_launch(
                run_dir,
                native_uuid=sid,
                cwd=str(cwd_dir),
                model=_valid_model(),
                effort=_valid_effort(),
                system_prompt="test prompt",
                environ=base_env,
                workflowy_url="http://127.0.0.1:8766/mcp",
                account=account,
                generation=bad,  # type: ignore[arg-type]
            )

    # Host.launch spawn environment sets CC_CONTEXT_GENERATION=str(generation) alongside
    # CC_CONTEXT_EXECUTION_ID and CC_CONTEXT_BINDING (even with a custom launch_builder double).
    class _CapturedSpawnEnv(Exception):
        def __init__(self, env: dict[str, str]) -> None:
            self.env = dict(env)

    def _fake_spawn(*_argv, **kwargs):
        raise _CapturedSpawnEnv(kwargs["env"])

    def _custom_builder(rdir: Path, **kw) -> dict:
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "prompt.md").write_text("p", encoding="utf-8")
        (rdir / "settings.json").write_text("{}", encoding="utf-8")
        (rdir / "mcp.json").write_text("{}", encoding="utf-8")
        return {
            "argv": ["/bin/true"],
            "env": {"PATH": "/usr/bin:/bin", "WORKFLOWY_MCP_BEARER": "tok"},
            "safe": {
                "account": account,
                "argv": ["/bin/true"],
                "workflowy_url": "http://127.0.0.1:8766/mcp",
                "prompt_sha256": "",
                "settings_sha256": "",
                "mcp_sha256": "",
                "removed_env_names": [],
            },
            "profile": {"env": {}},
        }

    import _test_u3_host_fixture
    from claude_headless import accounts as accounts_mod

    host_root = tmp_path / "host-root"
    sock = tmp_path / "host.sock"
    eng_store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _test_u3_host_fixture.seed_login_selection(
        eng_store,
        label=account["label"],
        config_dir=account["config_dir"],
        identity_value=accounts_mod.email_identity("test@example.test"),
        scope="acct-test/org-test",
    )
    f1_cfg = tmp_path / "oc_config.json"
    f1_cfg.write_text(
        json.dumps(
            {
                "claude_max_seats": 50,
                "claude_quota_seven_day": 0.97,
                "max_live_manager_forks": 12,
                "fork_context_limit": 0.65,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("claude_headless.channels.spawn", _fake_spawn)
    monkeypatch.setattr("claude_headless.accounts.account_environment", lambda env, acct: dict(env))

    h = host_mod.Host(
        root=host_root,
        socket_path=sock,
        launch_builder=_custom_builder,
        engine_store=eng_store,
        auth_reader=lambda _d: {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "email": "test@example.test",
            "subscriptionType": "max",
        },
        bound_usage_reader=lambda _d, *, login_expires_at: {
            "ok": True,
            "auth_refused": False,
            "profile_ok": True,
            "usage_ok": True,
            "scope": "acct-test/org-test",
            "usage": {"five_hour": {"utilization": 10.0}, "seven_day": {"utilization": 20.0}},
        },
        f1_config_path=f1_cfg,
    )
    try:
        spawn_sid = str(uuid.uuid4())
        with pytest.raises(_CapturedSpawnEnv) as captured:
            asyncio.run(
                h.launch(
                    native_uuid=spawn_sid,
                    cwd=str(cwd_dir),
                    model="anthropic/claude-haiku-5-5",
                    effort=_valid_effort(),
                    role="manager",
                    system_prompt="host launch test",
                    workflowy_url="http://127.0.0.1:8766/mcp",
                )
            )
        spawn_env = captured.value.env
        assert spawn_env["CC_CONTEXT_EXECUTION_ID"] == f"cc-{spawn_sid}"
        assert spawn_env["CC_CONTEXT_GENERATION"] == "1"
        assert spawn_env["CC_CONTEXT_BINDING"]
        assert session_identity(spawn_env) == f"cc-{spawn_sid}"
    finally:
        if getattr(h, "host_lock", None) is not None:
            os.close(h.host_lock)
        h.store.db.close()
        eng_store.close()


def test_other_identities_stripped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude and Neon launch environments carry exactly one identity and strip all others."""
    assert native_surface.env_runtime("CC_CONTEXT_GENERATION") == "harness"
    assert native_surface.env_runtime("CC_CONTEXT_EXECUTION_ID") == "harness"
    assert native_surface.env_runtime("AGY_CONTEXT_EXECUTION_ID") == "harness"
    assert native_surface.env_runtime("OPENCODE_SESSION_ID") == "opencode"

    polluted = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "WORKFLOWY_MCP_BEARER": "test-bearer-token",
        "CC_CONTEXT_EXECUTION_ID": "cc-leaked-parent",
        "CC_CONTEXT_GENERATION": "99",
        "CC_CONTEXT_BINDING": "leaked-binding",
        "AGY_CONTEXT_EXECUTION_ID": "agy-leaked-parent",
        "AGY_CONTEXT_GENERATION": "42",
        "AGY_CONTEXT_BINDING": "leaked-agy-binding",
        "OPENCODE_SESSION_ID": "ses_leaked_parent",
    }

    # Sanitized base has zero session identities.
    sanitized, removed = launch.sanitize_environment(polluted)
    for var in (
        "CC_CONTEXT_EXECUTION_ID",
        "CC_CONTEXT_GENERATION",
        "CC_CONTEXT_BINDING",
        "AGY_CONTEXT_EXECUTION_ID",
        "AGY_CONTEXT_GENERATION",
        "AGY_CONTEXT_BINDING",
        "OPENCODE_SESSION_ID",
    ):
        assert var not in sanitized
        assert var in removed
    with pytest.raises(IdentityRefused) as exc_info:
        session_identity(sanitized)
    assert exc_info.value.code == "no_identity"

    # Claude build_launch sets CC_CONTEXT_GENERATION and strips AGY_*/OPENCODE_*.
    run_dir = tmp_path / "claude-run"
    run_dir.mkdir()
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    claude_uuid = str(uuid.uuid4())
    spec = launch.build_launch(
        run_dir,
        native_uuid=claude_uuid,
        cwd=str(cwd_dir),
        model=_valid_model(),
        effort=_valid_effort(),
        system_prompt="clean claude",
        environ=polluted,
        workflowy_url="http://127.0.0.1:8766/mcp",
        account=_fake_account(tmp_path),
        generation=2,
    )
    claude_env = dict(spec["env"])
    claude_env["CC_CONTEXT_EXECUTION_ID"] = f"cc-{claude_uuid}"
    claude_env["CC_CONTEXT_BINDING"] = "fresh-binding"
    assert claude_env["CC_CONTEXT_GENERATION"] == "2"
    assert "OPENCODE_SESSION_ID" not in claude_env
    assert "AGY_CONTEXT_EXECUTION_ID" not in claude_env
    assert "AGY_CONTEXT_GENERATION" not in claude_env
    assert session_identity(claude_env) == f"cc-{claude_uuid}"

    # Neon antigravity.build_launch sets AGY_CONTEXT_* and strips CC_*/OPENCODE_*.
    neon_run = tmp_path / "neon-run"
    neon_run.mkdir()
    fake_cli = tmp_path / "fake-agy"
    fake_cli.write_bytes(b"#!/bin/sh\nexit 0\n")
    monkeypatch.setattr(antigravity, "CLI", str(fake_cli))
    monkeypatch.setattr(launch, "resolve_workflowy_endpoint", lambda *_a, **_kw: {"url": "http://127.0.0.1:8766/mcp", "source": "explicit"})
    monkeypatch.setattr(launch, "_resolve_bearer", lambda _env: "test-bearer-token")
    for k, v in polluted.items():
        monkeypatch.setenv(k, v)

    neon_eid = f"agy-{uuid.uuid4()}"
    neon_spec = antigravity.build_launch(
        execution_id=neon_eid,
        generation=4,
        run_dir=neon_run,
        host_socket=tmp_path / "host.sock",
        binding="neon-binding-token",
    )
    neon_env = neon_spec["env"]
    assert neon_env["AGY_CONTEXT_EXECUTION_ID"] == neon_eid
    assert neon_env["AGY_CONTEXT_GENERATION"] == "4"
    assert neon_env["AGY_CONTEXT_BINDING"] == "neon-binding-token"
    assert "CC_CONTEXT_EXECUTION_ID" not in neon_env
    assert "CC_CONTEXT_GENERATION" not in neon_env
    assert "OPENCODE_SESSION_ID" not in neon_env
    assert session_identity(neon_env) == neon_eid


def test_service_env_refuses_unreadable_manager_no_starter_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unreadable systemctl --user or passwd entry raises ServiceEnvironmentError with zero fallback."""
    assert not hasattr(service_env, "MANAGER_BASE")

    # 1. Non-zero systemctl exit raises ServiceEnvironmentError (no starter fallback).
    monkeypatch.setattr(
        service_env.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["systemctl"], 1, stdout="", stderr="bus down"),
    )
    with pytest.raises(service_env.ServiceEnvironmentError, match="exited 1"):
        service_env.service_environment("claude-host", starter={"HOME": "/starter/home", "PATH": "/starter/bin"})

    # 2. Empty systemctl output raises ServiceEnvironmentError.
    monkeypatch.setattr(
        service_env.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["systemctl"], 0, stdout="\n\n", stderr=""),
    )
    with pytest.raises(service_env.ServiceEnvironmentError, match="returned no names"):
        service_env.service_environment("claude-host", starter={"HOME": "/starter/home", "PATH": "/starter/bin"})

    # 3. OSError / SubprocessError from subprocess.run raises ServiceEnvironmentError.
    def _raise_os(*_a, **_kw):
        raise FileNotFoundError("systemctl missing")

    monkeypatch.setattr(service_env.subprocess, "run", _raise_os)
    with pytest.raises(service_env.ServiceEnvironmentError, match="failed"):
        service_env.service_environment("claude-host", starter={"HOME": "/starter/home"})

    # 4. --check exits 2 on ServiceEnvironmentError (not an unhandled traceback).
    assert service_env.main(["--check", "--service", "claude-host"]) == 2

    # 5. Unreadable or blank OS passwd entry raises ServiceEnvironmentError.
    monkeypatch.setattr(service_env, "_read_manager_env", lambda: {"LANG": "C.UTF-8"})
    monkeypatch.setattr(service_env, "_is_wsl", lambda: False)

    def _missing_pw(_uid):
        raise KeyError("no such uid")

    monkeypatch.setattr(service_env.pwd, "getpwuid", _missing_pw)
    with pytest.raises(service_env.ServiceEnvironmentError, match="passwd"):
        service_env.service_environment("claude-host", starter={"HOME": "/starter/home"})

    monkeypatch.setattr(service_env.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir="   "))
    with pytest.raises(service_env.ServiceEnvironmentError, match="blank home"):
        service_env.service_environment("claude-host", starter={"HOME": "/starter/home"})


def test_service_env_clean_boot_path_from_native_surface_no_starter_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOME comes from pwd.getpwuid; PATH comes from native_surface base_posix_path (never starter PATH)."""
    fake_home = str(tmp_path / "passwd-home")
    monkeypatch.setattr(service_env.pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=fake_home))
    monkeypatch.setattr(
        service_env,
        "_read_manager_env",
        lambda: {
            "HOME": "/wrong/manager/home",
            "LANG": "C.UTF-8",
            "SHELL": "/bin/bash",
            "PATH": "/opt/manager/bin:/usr/bin",
            "CC_CONTEXT_EXECUTION_ID": "cc-should-be-stripped",
            "OPENCODE_SESSION_ID": "ses_should_be_stripped",
        },
    )
    monkeypatch.setattr(service_env, "_is_wsl", lambda: False)

    starter = {
        "HOME": "/wrong/starter/home",
        "PATH": "/evil/starter/bin:/another/starter/bin",
        "TERM": "xterm-256color",
        # Deleted claude-host starter names must NOT be copied from starter:
        "OC_CLAUDE_HOST_SOCKET": "/tmp/forged.sock",
        "OC_NEON_LOGIN_PATH": "/tmp/forged-login",
        "CLAUDE_HOST_READER_QUERIES": "1",
        "CLAUDE_HOST_READER_DOOR": "1",
        "CLAUDE_HOST_READER_TRACE": "1",
    }

    built = service_env.service_environment("claude-host", starter=starter)
    assert built.env["HOME"] == fake_home
    assert built.env["TERM"] == "xterm-256color"
    for removed_key in (
        "OC_CLAUDE_HOST_SOCKET",
        "OC_NEON_LOGIN_PATH",
        "CLAUDE_HOST_READER_QUERIES",
        "CLAUDE_HOST_READER_DOOR",
        "CLAUDE_HOST_READER_TRACE",
        "CC_CONTEXT_EXECUTION_ID",
        "OPENCODE_SESSION_ID",
    ):
        assert removed_key not in built.env

    expected_base = native_surface.path_config()["base_posix_path"]
    assert expected_base == ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
    path_parts = built.env["PATH"].split(os.pathsep)
    assert path_parts[:3] == [f"{fake_home}/.local/bin", f"{fake_home}/.opencode/bin", "/opt/manager/bin"]
    for entry in expected_base:
        assert entry in path_parts
    assert "/evil/starter/bin" not in path_parts
    assert "/another/starter/bin" not in path_parts
    assert len(path_parts) == len(set(path_parts))  # deduplicated

    # Exact record shape.
    assert built.record["fallback"] is False
    assert built.record["built"] == ["HOME", "PATH"]
    assert built.record["manager"] == ["HOME", "LANG", "PATH", "SHELL"]
    assert built.record["starter"] == ["TERM"]

    # Clean boot when systemctl --user exports NO PATH: still gets base_posix_path, never starter PATH.
    monkeypatch.setattr(service_env, "_read_manager_env", lambda: {"LANG": "C.UTF-8"})
    built_no_mgr_path = service_env.service_environment("claude-host", starter=starter)
    assert built_no_mgr_path.env["PATH"].split(os.pathsep) == [
        f"{fake_home}/.local/bin",
        f"{fake_home}/.opencode/bin",
        *expected_base,
    ]

    # Verify _load rejects missing, empty, whitespace, or relative base_posix_path with InventoryError.
    for bad_path_block in (
        "[path]\nwsl_system_tail = []\nwindows_user_tail = []\n",
        "[path]\nbase_posix_path = []\nwsl_system_tail = []\nwindows_user_tail = []\n",
        '[path]\nbase_posix_path = ["relative/bin"]\nwsl_system_tail = []\nwindows_user_tail = []\n',
        '[path]\nbase_posix_path = [" /usr/bin "]\nwsl_system_tail = []\nwindows_user_tail = []\n',
        '[path]\nbase_posix_path = [""]\nwsl_system_tail = []\nwindows_user_tail = []\n',
    ):
        bad_toml = tmp_path / "bad_surface.toml"
        bad_toml.write_text("schema = 1\n" + bad_path_block, encoding="utf-8")
        with pytest.raises(native_surface.InventoryError):
            native_surface._load(bad_toml)

    # Verify _is_wsl and _windows_user_profile never swallow errors silently.
    monkeypatch.undo()
    missing_interop = tmp_path / "no-interop"
    missing_proc_ver = tmp_path / "no-proc-version"
    monkeypatch.setattr(service_env, "_WSL_INTEROP", missing_interop)
    monkeypatch.setattr(service_env, "_PROC_VERSION", missing_proc_ver)
    with pytest.raises(service_env.ServiceEnvironmentError, match="cannot read"):
        service_env._is_wsl()

    class _DeniedPath:
        def stat(self):
            raise PermissionError("denied")

        def __str__(self) -> str:
            return "/proc/sys/fs/binfmt_misc/WSLInterop"

    monkeypatch.setattr(service_env, "_WSL_INTEROP", _DeniedPath())
    with pytest.raises(service_env.ServiceEnvironmentError, match="cannot stat"):
        service_env._is_wsl()

    # _windows_user_profile returns None strictly when cmd.exe is not installed.
    monkeypatch.setattr(service_env, "_CMD", str(tmp_path / "missing-cmd.exe"))
    monkeypatch.setattr(service_env.shutil, "which", lambda _name: None)
    assert service_env._windows_user_profile() is None

    # Non-ENOENT OSError on _CMD raises ServiceEnvironmentError.
    def _deny_stat(_p):
        raise PermissionError("cmd stat denied")

    monkeypatch.setattr(service_env.os, "stat", _deny_stat)
    with pytest.raises(service_env.ServiceEnvironmentError, match="cannot stat"):
        service_env._windows_user_profile()

    # cmd.exe present: non-zero exit, unexpanded %USERPROFILE%, and non-zero/empty wslpath raise.
    fake_cmd = tmp_path / "cmd.exe"
    fake_cmd.write_text("", encoding="utf-8")
    monkeypatch.undo()
    monkeypatch.setattr(service_env, "_CMD", str(fake_cmd))
    monkeypatch.setattr(
        service_env.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["cmd.exe"], 1, stdout="", stderr="err"),
    )
    with pytest.raises(service_env.ServiceEnvironmentError, match="exited 1"):
        service_env._windows_user_profile()

    monkeypatch.setattr(
        service_env.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["cmd.exe"], 0, stdout="%USERPROFILE%\r\n", stderr=""),
    )
    with pytest.raises(service_env.ServiceEnvironmentError, match="non-path USERPROFILE"):
        service_env._windows_user_profile()

    calls = iter([
        subprocess.CompletedProcess(["cmd.exe"], 0, stdout="C:\\Users\\tester\r\n", stderr=""),
        subprocess.CompletedProcess(["wslpath"], 1, stdout="", stderr="bad"),
    ])
    monkeypatch.setattr(service_env.subprocess, "run", lambda *_a, **_kw: next(calls))
    with pytest.raises(service_env.ServiceEnvironmentError, match="wslpath exited 1"):
        service_env._windows_user_profile()

    # Verify _read_manager_env passes NO timeout= argument to subprocess.run.
    seen_kwargs: dict = {}

    def _capture_run(cmd, **kwargs):
        seen_kwargs.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="LANG=C.UTF-8\n", stderr="")

    monkeypatch.setattr(service_env.subprocess, "run", _capture_run)
    assert service_env._read_manager_env() == {"LANG": "C.UTF-8"}
    assert "timeout" not in seen_kwargs
