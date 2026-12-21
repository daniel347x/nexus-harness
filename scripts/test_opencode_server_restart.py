"""Unit 3 C3 locked tests for opencode_server.py and restart_oc_server.sh."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import opencode_server as s  # noqa: E402
from oc_client import OpenCodeError  # noqa: E402
import service_env as service_env_module  # noqa: E402

SERVER_PY = SCRIPTS / "opencode_server.py"
RESTART_SH = SCRIPTS / "restart_oc_server.sh"

EMPTY_BUILD = service_env_module.Built(
    env={"HOME": "/tmp/fixture", "PATH": "/usr/bin:/bin"},
    record={
        "service": "opencode",
        "inventory": "fixture",
        "manager": [],
        "starter": [],
        "built": ["PATH"],
        "set": [],
        "fallback": False,
        "path_skipped": [],
    },
)


@pytest.fixture(autouse=True)
def private_restart_lock(tmp_path, monkeypatch):
    """Service-path unit tests never create or use the shared restart lock."""
    real_open = open

    def local_open(path, *args, **kwargs):
        if path == f'/tmp/opencode-restart-{os.getuid()}.lock':
            path = tmp_path / 'restart.lock'
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(s, 'open', local_open, raising=False)


@pytest.mark.parametrize('base,hostname,port', [
    ('http://fixture.local:14096', 'fixture.local', 14096),
    ('https://[::1]:14443', '::1', 14443),
])
def test_tracked_origin_drives_service_settings_and_pty_source(tmp_path, monkeypatch, base, hostname, port):
    routes = tmp_path / 'transport_routes.json'
    routes.write_text(json.dumps({'schema': 'transport-routes/1', 'opencode_base': base}))
    monkeypatch.setattr(s.transport_routes, 'DATA_PATH', routes)
    monkeypatch.setattr(s, 'service_env', lambda: {})
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return Mock(returncode=0, stdout='{}', stderr='')
    monkeypatch.setattr(s.subprocess, 'run', run)
    s.ensure_service_settings()
    assert [str(s.BINARY), 'service', 'set', 'hostname', hostname] in calls
    assert [str(s.BINARY), 'service', 'set', 'port', str(port)] in calls
    monkeypatch.setattr(s, 'oc_info', lambda: {'pid': 42, 'id': 'fixture'})
    ticket = {'directory': '/fixture', 'instanceID': 'instance', 'ticket': 'ticket',
              'expiresAt': s.time.time() * 1000 + 100000}
    monkeypatch.setattr(s, 'oc_call', lambda *args, **kwargs: {'handoff': ticket})
    record, _ = s.request_pty_handoff(42)
    assert record['source'] == {'pid': 42, 'id': 'fixture', 'url': base}
    # The owner reads at the act, rather than retaining an import-time origin.
    routes.write_text(json.dumps({'schema': 'transport-routes/1', 'opencode_base': 'http://changed.local:14097'}))
    record, _ = s.request_pty_handoff(42)
    assert record['source']['url'] == 'http://changed.local:14097'


def test_activate_has_no_retired_fetch_wrapper_warning(tmp_path, monkeypatch, capsys):
    commit = 'a' * 40
    binary = tmp_path / 'opencode'
    binary.touch()
    monkeypatch.setattr(s, 'BINARY', binary)
    monkeypatch.setattr(s, 'probe_candidate_config', lambda **kwargs: None)
    monkeypatch.setattr(s, 'install_files', lambda: False)
    monkeypatch.setattr(s.published_source, 'identity_from_file', lambda path: {'commit': commit})

    def verified(**kwargs):
        assert kwargs['expected_commit'] == commit
        return {'companion_source': {'commit': commit}, 'plugins': [], 'plugin_dir': '/fixture/plugins'}
    monkeypatch.setattr(s, 'verify_active_plugin_source', verified)
    assert s.main(['--activate']) == 0
    text = capsys.readouterr().out
    assert 'Active companion plugin RPC' in text
    assert 'fetch wrapper' not in text and 'mcp-fetch-timeout' not in text


def test_service_pid_http_only_no_service_json_fallback(tmp_path, monkeypatch):
    """service_pid reads HTTP GET /api/info pid only; HTTP errors raise visibly and never fall back to service.json or os.kill."""
    source = SERVER_PY.read_text(encoding="utf-8")
    assert not hasattr(s, "service_registration")
    assert "os.kill(" not in source
    assert "XDG_STATE_HOME" not in source

    # Even if a valid service.json exists on disk, an HTTP error from /api/info raises visibly.
    state_dir = tmp_path / ".local" / "state" / "opencode"
    state_dir.mkdir(parents=True)
    (state_dir / "service.json").write_text(json.dumps({"pid": os.getpid(), "url": "http://127.0.0.1:4096"}))
    monkeypatch.setattr(s, "HOME", tmp_path)

    with patch.object(s, "oc_info", return_value={"pid": 4321, "version": "2.5.1"}):
        assert s.service_pid() == 4321

    with patch.object(s, "oc_info", side_effect=OpenCodeError(503, "Unavailable", "down")):
        with pytest.raises(OpenCodeError):
            s.service_pid()

    with patch.object(s, "oc_info", return_value={"version": "2.5.1"}):
        with pytest.raises(RuntimeError, match="invalid pid"):
            s.service_pid()

    # stop_service_warm uses close_task.open_verified_pidfd (I-9 verified) + pidfd_send_signal + select([fd]).
    witness = {"pid": 777, "pid_start": 12345, "boot_id": "boot-abc"}
    with patch.object(s.close_task, "open_verified_pidfd", return_value=("alive", 55)) as verified, \
         patch.object(s.signal, "pidfd_send_signal") as send_sig, \
         patch.object(s.select, "select") as wait_sel, \
         patch.object(s.os, "close") as close_fd:
        s.stop_service_warm(777, "Warm", witness=witness)
    verified.assert_called_once_with(777, 12345, "boot-abc")
    send_sig.assert_called_once_with(55, s.signal.SIGTERM)
    wait_sel.assert_called_once_with([55], [], [])
    close_fd.assert_called_once_with(55)

    with patch.object(s.close_task, "open_verified_pidfd", return_value=("not_known", None)):
        with pytest.raises(RuntimeError, match="not_known"):
            s.stop_service_warm(777, "Warm", witness=witness)


def test_no_active_list_refusal_or_60s_sleep_poll(tmp_path, monkeypatch):
    """No check_running_managers, no /api/session/active refusal, no 60 s sleep poll; proxy uses systemctl reload."""
    source = SERVER_PY.read_text(encoding="utf-8")
    sh_source = RESTART_SH.read_text(encoding="utf-8")
    assert not hasattr(s, "check_running_managers")
    assert "check_running_managers" not in source
    assert "--check-managers" not in source
    assert "--check-managers" not in sh_source
    assert "oc_status" not in source
    assert "/api/session/active" not in source
    # The one wait allowed: while_opencode_loads, the re-read while OpenCode 2.5.1 is still loading agents and plugins.
    assert source.count("time.sleep") == 2 and "time.sleep(0.25)" in source.split("def while_opencode_loads", 1)[1].split("\ndef ", 1)[0]
    assert "sleep=time.sleep" in source.split("def read_mcp_states", 1)[1].split("\ndef ", 1)[0]

    # replace_service calls service_pid ONCE after opencode service start and raises immediately if PID did not change.
    monkeypatch.setattr(s, "HOME", tmp_path)
    monkeypatch.setattr(s, "service_built", lambda: EMPTY_BUILD)
    monkeypatch.setattr(s, "request_pty_handoff", lambda pid: (None, "no handoff"))
    monkeypatch.setattr(s, "stop_service_warm", lambda *a, **kw: None)
    monkeypatch.setattr(s, "ensure_service_settings", lambda: None)
    monkeypatch.setattr(s, "_install_opencode_unit", lambda: None)
    state = {'ok': True, 'active_state': 'active', 'result': 'success', 'main_pid': 900,
             'control_group': '/fixture/unit', 'exec_main_status': None}
    monkeypatch.setattr(s.oc_engine, "unit_state", lambda *a, **kw: state)
    monkeypatch.setattr(s.memory_cap_exec, "cgroup", lambda pid: '/fixture/unit')

    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return Mock(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(s.subprocess, "run", fake_run)
    routed_cfg = {"providers": {"anthropic": {"settings": {"baseURL": "http://127.0.0.1:4097/v1"}}}}

    pid_calls = Mock(return_value=900)
    monkeypatch.setattr(s, "service_pid", pid_calls)
    new_pid, handed = s.replace_service(100, warm=False, cfg=routed_cfg)
    assert new_pid == 900 and handed is None
    assert pid_calls.call_count == 1
    assert ["systemctl", "reload", "oc-payload-proxy.service"] in calls

    # If the single GET /api/info still returns old_pid, replace_service refuses immediately with no sleep retry.
    stale_calls = Mock(return_value=100)
    monkeypatch.setattr(s, "service_pid", stale_calls)
    state['main_pid'] = 100
    with pytest.raises(RuntimeError, match="did not report a new server PID"):
        s.replace_service(100, warm=True, cfg={})
    assert stale_calls.call_count == 1


def test_no_strand_sweep():
    """sweep_strands is deleted whole from opencode_server.py and restart_oc_server.sh."""
    source = SERVER_PY.read_text(encoding="utf-8")
    sh_source = RESTART_SH.read_text(encoding="utf-8")
    assert not hasattr(s, "sweep_strands")
    assert "sweep_strands" not in source
    assert "oc_strands" not in source
    assert "strand sweep" not in sh_source.lower()


def test_no_plugin_source_or_mcp_poll_loops(tmp_path, monkeypatch):
    """Plugin RPC, handoff report, running_shell_jobs, and MCP status each read ONCE with zero swallows; explicit --receipt-file works."""
    source = SERVER_PY.read_text(encoding="utf-8")
    sh_source = RESTART_SH.read_text(encoding="utf-8")
    # The one wait allowed: while_opencode_loads, the re-read while OpenCode 2.5.1 is still loading agents and plugins.
    assert source.count("time.sleep") == 2 and "time.sleep(0.25)" in source.split("def while_opencode_loads", 1)[1].split("\ndef ", 1)[0]
    assert "sleep=time.sleep" in source.split("def read_mcp_states", 1)[1].split("\ndef ", 1)[0]
    assert "except Exception" not in source
    for removed in (
        "billing-identity",
        "retired-conductor-guard",
        "OC_RECEIPT_FILE",
        "OPENCODE_SERVICE_PORT",
        "OPENCODE_PROBE_PORT",
        "OPENCODE_PASSWORD",
        "OPENCODE_BASE",
    ):
        assert removed not in source, f"{removed!r} still in opencode_server.py"
        assert removed not in sh_source, f"{removed!r} still in restart_oc_server.sh"
    assert "billing-identity.ts" not in s.COMPANION_LEGACY_PLUGIN_FILES
    assert "opencode-companion.billing-identity" not in s.COMPANION_EXPECTED_PLUGIN_IDS
    assert "opencode-companion.retired-conductor-guard" not in s.COMPANION_EXPECTED_PLUGIN_IDS

    # verify_active_plugin_source calls RPC exactly once and raises on failure or mismatch.
    rpc_mock = Mock(side_effect=RuntimeError("rpc down"))
    with patch.object(s, "fetch_plugin_source_rpc", rpc_mock):
        with pytest.raises(RuntimeError, match="rpc down"):
            s.verify_active_plugin_source()
    assert rpc_mock.call_count == 1

    # running_shell_jobs propagates HTTP errors instead of swallowing to set().
    with patch.object(s, "oc_get", side_effect=OpenCodeError(500, "Err", "boom")):
        with pytest.raises(OpenCodeError):
            s.running_shell_jobs()

    # report_handoff calls /api/experimental/job?kind=shell exactly once even when a job is missing.
    get_mock = Mock(return_value=[{"id": "sh_1"}])
    with patch.object(s, "oc_get", get_mock):
        s.report_handoff({"sh_1", "sh_2"})
    assert get_mock.call_count == 1

    # --receipt-file writes Contract C v2 receipt explicitly without OC_RECEIPT_FILE in env.
    receipt_path = tmp_path / "receipt.json"
    binary = tmp_path / "opencode"
    binary.touch()
    monkeypatch.setattr(s, "BINARY", binary)
    monkeypatch.setattr(s, "repo_config", lambda: {})
    monkeypatch.setattr(s, "probe_candidate_config", lambda **kw: None)
    monkeypatch.setattr(s.fcntl, "flock", lambda *a, **kw: None)
    rc = s.main(["--check", "--receipt-file", str(receipt_path)])
    assert rc == 0
    written = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert written["schema_version"] == 2
    assert written["outcome"] == "dry_run"


def test_probe_candidate_config_no_poll_sleep_or_proc_swallow(tmp_path, monkeypatch):
    """inotify_instances fails closed on unreadable /proc; probe_candidate_config reads stdout readiness once with HOME isolation and refuses candidate_not_ready."""
    # 1. Unreadable /proc limit raises RuntimeError('inotify_headroom_not_known: ...') — never (0, 0).
    empty_proc = tmp_path / "fake-proc"
    empty_proc.mkdir()
    with pytest.raises(RuntimeError, match="inotify_headroom_not_known"):
        s.inotify_instances(proc_root=empty_proc)

    # 2. probe_candidate_config refuses inotify_headroom_not_known visibly when inotify_instances fails.
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    (repo / "plugins").mkdir(parents=True)
    (repo / "config" / "opencode.json").write_text("{}")
    cfg_home = tmp_path / "installed-cfg"
    cfg_home.mkdir()
    monkeypatch.setattr(s, "REPO", repo)
    monkeypatch.setattr(s, "CONFIG_HOME", cfg_home)
    monkeypatch.setattr(s, "rendered_agent_bytes", lambda: {})
    monkeypatch.setattr(s, "repo_agents", lambda: [])
    monkeypatch.setattr(s.prompt_composer, "check_all_profiles", lambda: [])
    monkeypatch.setattr(s.subprocess, "run", lambda *a, **kw: Mock(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(s, "inotify_instances", Mock(side_effect=RuntimeError("inotify_headroom_not_known: EACCES")))
    problem = s.probe_candidate_config(port=14098)
    assert problem is not None and "inotify_headroom_not_known" in problem

    # 3. Blocking stdout read: early exit without listening/password lines refuses candidate_not_ready immediately,
    #    and env uses HOME=root without OPENCODE_PASSWORD or XDG_STATE_HOME.
    monkeypatch.setattr(s, "inotify_instances", lambda: (0, 1024))
    captured_env: dict[str, str] = {}

    class EarlyExitProc:
        pid = 999999
        returncode = 1
        stdout = io.StringIO("")

        def wait(self, timeout=None):
            return 1

    def fake_service_env(name, extra=None):
        captured_env.clear()
        captured_env.update(extra or {})
        return service_env_module.Built(env=dict(captured_env), record=EMPTY_BUILD.record)

    monkeypatch.setattr(s.service_env_module, "service_environment", fake_service_env)
    monkeypatch.setattr(s.subprocess, "Popen", lambda *a, **kw: EarlyExitProc())
    monkeypatch.setattr(s.os, "killpg", lambda *a, **kw: (_ for _ in ()).throw(ProcessLookupError()))

    refusal = s.probe_candidate_config(port=14098)
    assert refusal is not None and "candidate_not_ready" in refusal
    assert "HOME" in captured_env
    assert "OPENCODE_PASSWORD" not in captured_env
    assert "XDG_STATE_HOME" not in captured_env

    # 4. Blocking stdout read with listening + password lines executes ONE /api/info, ONE /api/agent, ONE plugin RPC.
    class ReadyProc:
        pid = 999998
        returncode = 0
        stdout = io.StringIO("server listening on http://127.0.0.1:14098\nserver password secret-pw\n")

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(s.subprocess, "Popen", lambda *a, **kw: ReadyProc())
    get_calls: list[tuple[str, str, str]] = []

    def fake_http_get(base, path, password, timeout=5):
        get_calls.append((base, path, password))
        if path == "/api/info":
            return {"version": "2.5.1", "pid": 999998}
        if path == "/api/agent":
            return []
        raise AssertionError(path)

    monkeypatch.setattr(s, "http_get", fake_http_get)
    monkeypatch.setattr(
        s,
        "verify_active_plugin_source",
        lambda **kw: {"schema": 1, "plugins": sorted(s.COMPANION_EXPECTED_PLUGIN_IDS)},
    )
    assert s.probe_candidate_config(port=14098) is None
    assert get_calls == [
        ("http://127.0.0.1:14098", "/api/info", "secret-pw"),
        ("http://127.0.0.1:14098", "/api/agent", "secret-pw"),
    ]

    # 5. OpenCode 2.5.1 answers /api/agent with [] until its agents are loaded: the probe reads again until the list
    #    fills, then checks it, instead of refusing every repo agent as "not loaded".
    ReadyProc.stdout = io.StringIO("server listening on http://127.0.0.1:14098\nserver password secret-pw\n")
    answers = [[], [], [{"id": "build"}, {"id": "alpha"}]]
    agent_reads: list[int] = []

    def filling_http_get(base, path, password, timeout=5):
        if path == "/api/info":
            return {"version": "2.5.1", "pid": 999998}
        if path == "/api/agent":
            agent_reads.append(1)
            return answers[min(len(agent_reads) - 1, len(answers) - 1)]
        raise AssertionError(path)

    monkeypatch.setattr(s, "http_get", filling_http_get)
    monkeypatch.setattr(s, "repo_agents", lambda: ["alpha"])
    monkeypatch.setattr(s.time, "sleep", lambda _seconds: None)
    assert s.probe_candidate_config(port=14098) is None
    assert len(agent_reads) == 3


def test_inotify_instances_skips_unreadable_own_fd_tables(tmp_path, monkeypatch):
    """An own-UID process whose fd table raises PermissionError (systemd --user, (sd-pam)) is skipped, not fatal."""
    proc = tmp_path / "proc"
    (proc / "sys" / "fs" / "inotify").mkdir(parents=True)
    (proc / "sys" / "fs" / "inotify" / "max_user_instances").write_text("128\n")
    (proc / "101" / "fd").mkdir(parents=True)
    real_iterdir = s.Path.iterdir

    def iterdir(self):
        if self == proc / "101" / "fd":
            raise PermissionError(13, "Permission denied")
        return real_iterdir(self)

    monkeypatch.setattr(s.Path, "iterdir", iterdir)
    assert s.inotify_instances(proc_root=proc) == (0, 128)
