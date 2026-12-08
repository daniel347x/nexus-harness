"""P2 rev 2.5 (§4.8.2 (c)): a closed Neon start gate survives a real host process SIGKILL, and old hosts answer
not_advertised on drain and gate verbs."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import pytest

import oc_neon_switch
import session_card as sc
from claude_headless import errors
from claude_headless.antigravity import NEON_GATE_META_KEY, QUICK_SOURCE
from claude_headless.client import Client, HostError, HostNotSent
from claude_headless.store import Store
from test_neon_account import EMAIL_A, sha_id, write_login, write_registry


HOST_BOOT = r'''
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, os.environ["OC_SCRIPTS_DIR"])
from claude_headless.host import Host

async def main():
    host = Host(
        Path(os.environ["OC_TEST_STATE_ROOT"]),
        Path(os.environ["OC_CLAUDE_HOST_SOCKET"]),
        launch_builder=lambda **kw: None,
        auth_check=lambda: {},
        agy_launch_builder=lambda record, binding: {"argv": [sys.executable, "-c", "pass"], "env": {}, "mcp_servers": [], "safe": {}},
    )
    await host.serve()

asyncio.run(main())
'''


def _wait_health(sock: Path, timeout: float = 10.0) -> dict:
    cli = Client(sock)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return cli.request("health", connect_wait=False, deadline=time.monotonic() + 1.0)
        except (HostNotSent, HostError, OSError, TimeoutError):
            time.sleep(0.05)
    raise AssertionError(f"scratch host did not answer health at {sock}")


def _clean_env(scripts_dir: Path, state_root: Path, sock: Path, login_file: Path, reg_file: Path) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith(("CLAUDE", "CC_CONTEXT_", "AGY_CONTEXT_"))
        and k not in ("OPENCODE_SESSION_ID", "OPENCODE_API_URL")
    }
    env.update(
        OC_SCRIPTS_DIR=str(scripts_dir),
        OC_TEST_STATE_ROOT=str(state_root),
        OC_CLAUDE_HOST_SOCKET=str(sock),
        OC_NEON_LOGIN_PATH=str(login_file),
        OC_SUBSCRIPTIONS=str(reg_file),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def test_closed_gate_survives_real_host_sigkill(tmp_path):
    """Real scratch host process closes an open gate, is killed with SIGKILL, and a new host on the same
    state root reads the gate closed and refuses launch with neon_gate_closed."""
    short_dir = Path(tempfile.mkdtemp(prefix="ng-", dir="/tmp"))
    proc1 = proc2 = None
    try:
        state_root = short_dir / "host"
        sock = short_dir / "h.sock"
        login_file = write_login(short_dir / "login.json", EMAIL_A)
        reg_file = write_registry(short_dir / "subs.json", {"personal": EMAIL_A})
        scripts_dir = Path(__file__).resolve().parent

        # Seed an OPEN gate in the store so that a memory-only gate implementation would fail after SIGKILL!
        seed_store = Store(state_root)
        seed_store.meta_put(NEON_GATE_META_KEY, {
            "state": "open",
            "epoch": 2,
            "account": {"identity": sha_id(EMAIL_A), "label": "neon:personal"},
            "at": time.time(),
            "decider": sc.decider("dan", "seed-open"),
            "reason": "operator",
        })
        seed_store.db.close()

        env = _clean_env(scripts_dir, state_root, sock, login_file, reg_file)
        boot = short_dir / "boot.py"
        boot.write_text(HOST_BOOT, encoding="utf-8")

        # Start host #1 and confirm it reads the seeded OPEN gate
        proc1 = subprocess.Popen([sys.executable, "-u", str(boot)], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        health1 = _wait_health(sock)
        assert "neon_gate" in health1["antigravity_operations"]
        cli = Client(sock)
        st1 = cli.call("antigravity", operation="neon_gate", action="status")
        assert st1["gate"]["state"] == "open" and st1["gate"]["epoch"] == 2

        # Close the gate through host #1, then immediately kill host #1 with SIGKILL
        closed = cli.call("antigravity", operation="neon_gate", action="close",
                          decider=sc.decider("dan", "sigkill-proof"))
        assert closed["gate"]["state"] == "closed" and closed["gate"]["epoch"] == 3
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait(timeout=5)
        proc1 = None

        # Start host #2 on the EXACT same state root and socket
        proc2 = subprocess.Popen([sys.executable, "-u", str(boot)], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _wait_health(sock)
        st2 = cli.call("antigravity", operation="neon_gate", action="status")
        assert st2["gate"]["state"] == "closed"
        assert st2["gate"]["epoch"] == 3
        assert st2["gate"]["reason"] == "operator"
        assert st2["gate"]["account"] == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}

        # Launch on host #2 is refused neon_gate_closed and writes nothing!
        with pytest.raises(HostError) as exc:
            cli.call(
                "antigravity", operation="launch",
                host_uuid=str(uuid.uuid4()), model="gemini-4-neon", effort="xhigh",
                system_prompt="must not start", doctrine_source=str(QUICK_SOURCE),
                agent="quick-neon-xhigh", program="[ap:PROG]", socket="[ap:SOCK]",
                parent=None, labels={"kind": "seat", "quick": True},
            )
        assert exc.value.code == errors.NEON_GATE_CLOSED
    finally:
        for proc in (proc1, proc2):
            if proc is not None and proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        import shutil
        shutil.rmtree(short_dir, ignore_errors=True)


def test_cli_drain_and_gate_answer_not_advertised_on_old_host(capsys):
    short_dir = Path(tempfile.mkdtemp(prefix="ngold-", dir="/tmp"))
    sock_path = short_dir / "old.sock"
    stop = threading.Event()

    def serve():
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(sock_path))
        srv.listen(4)
        srv.settimeout(0.1)
        try:
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except TimeoutError:
                    continue
                with conn:
                    hdr = conn.recv(8)
                    if len(hdr) < 8:
                        continue
                    n = struct.unpack("!Q", hdr)[0]
                    _ = conn.recv(n)
                    reply = json.dumps({
                        "ok": True,
                        "result": {"implemented": ["health"], "antigravity_operations": ["launch", "send"]},
                    }).encode("utf-8")
                    conn.sendall(struct.pack("!Q", len(reply)) + reply)
        finally:
            srv.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + 3.0
        while not sock_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        for argv in (
            ["drain", "--json", "--socket", str(sock_path)],
            ["gate", "status", "--json", "--socket", str(sock_path)],
            ["gate", "close", "--json", "--socket", str(sock_path)],
            ["gate", "open", "--account", "neon:personal", "--json", "--socket", str(sock_path)],
        ):
            rc = oc_neon_switch.main(argv)
            out = json.loads(capsys.readouterr().out)
            assert rc == 1 and out["ok"] is False and out["error"]["code"] == "not_advertised"
    finally:
        stop.set()
        t.join(timeout=2.0)
        import shutil
        shutil.rmtree(short_dir, ignore_errors=True)
