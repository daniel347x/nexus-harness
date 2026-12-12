"""Real-boundary OpenCode directory plugin package, RPC readback, and upgrade tests (§6.2, §9.3).

Launches a real throwaway ~/.opencode/bin/opencode serve process on isolated XDG dirs and
an ephemeral port to prove native directory plugin loading and live POST
/api/rpc/opencode-companion.source/status attestation, alongside bridge-path,
mcp-fetch-timeout capturedSource, and oc_upgrade.sh refresh proofs.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_catalog  # noqa: E402
import opencode_server as s  # noqa: E402
import prompt_composer  # noqa: E402
import published_source  # noqa: E402
from test_published_source_fixture import (  # noqa: E402
    WORKTREE_REPO,
    build_published_source_harness,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stage_bound_snapshot_with_plugins(tmp_path: Path) -> tuple[Path, str]:
    """Create a real materialized snapshot containing the worktree's full plugins/ directory."""
    plugins_dir = WORKTREE_REPO / "plugins"
    extra: dict[str, str | bytes] = {}
    for p in sorted(plugins_dir.iterdir()):
        if p.is_file():
            extra[f"plugins/{p.name}"] = p.read_bytes()
    harness = build_published_source_harness(tmp_path, extra_companion_files=extra)
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    snap = store.select_published("opencode-companion", refresh=False)
    return snap.root, snap.commit


def test_throwaway_opencode_loads_directory_package_and_rpc_reports_commit(tmp_path: Path) -> None:
    """Real ~/.opencode/bin/opencode serve loads <snapshot>/plugins and answers opencode-companion.source/status."""
    binary = s.BINARY
    if not binary.is_file():
        pytest.skip(f"OpenCode binary not installed at {binary}")

    snap_root, commit = _stage_bound_snapshot_with_plugins(tmp_path)
    plugin_dir = (snap_root / "plugins").resolve()
    cfg_root = tmp_path / "oc-probe"
    oc_cfg = cfg_root / "config" / "opencode"
    oc_cfg.mkdir(parents=True)
    # Minimal valid OpenCode config referencing ONLY the bound directory plugin package (no MCP network deps).
    (oc_cfg / "opencode.json").write_text(
        json.dumps({"plugins": [str(plugin_dir)]}, indent=2) + "\n",
        encoding="utf-8",
    )

    port = _free_port()
    password = secrets.token_urlsafe(24)
    env = dict(
        os.environ,
        XDG_CONFIG_HOME=str(cfg_root / "config"),
        XDG_DATA_HOME=str(cfg_root / "data"),
        XDG_STATE_HOME=str(cfg_root / "state"),
        OPENCODE_PASSWORD=password,
    )
    env.pop("OPENCODE_SERVER_PASSWORD", None)
    log_path = cfg_root / "probe.log"
    with log_path.open("wb") as out:
        proc = subprocess.Popen(
            [str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(port), "--print-logs", "--log-level", "warn"],
            cwd=str(cfg_root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 45.0
        while True:
            if proc.poll() is not None:
                pytest.fail(f"throwaway OpenCode exited {proc.returncode}: {log_path.read_text(errors='replace')[-2000:]}")
            try:
                info = s.http_get(base, "/api/info", password, timeout=2.0)
                if info.get("version"):
                    break
            except (OSError, ValueError, RuntimeError):
                pass
            if time.monotonic() >= deadline:
                pytest.fail(f"throwaway OpenCode never answered /api/info: {log_path.read_text(errors='replace')[-2000:]}")
            time.sleep(0.25)

        # Trigger location boot so plugins activate.
        s.http_get(base, "/api/agent", password, timeout=60.0)

        rpc = s.verify_active_plugin_source(
            expected_commit=commit,
            expected_plugin_dir=plugin_dir,
            base=base,
            password=password,
            wait_seconds=15.0,
        )
        assert rpc["schema"] == 1
        assert "mode" not in rpc
        assert rpc["companion_source"]["commit"] == commit
        assert Path(rpc["plugin_dir"]).resolve() == plugin_dir
        assert set(rpc["plugins"]) == set(s.COMPANION_EXPECTED_PLUGIN_IDS)
        assert len(rpc["plugins"]) == 12
        assert rpc["mcp_fetch_wrapper_source"]["commit"] == commit
        assert isinstance(rpc["pid"], int) and rpc["pid"] > 0
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_failed_candidate_fallback_keeps_old_rpc_and_fails_verification(tmp_path: Path) -> None:
    """If OpenCode falls back to an older activation commit, verify_active_plugin_source fails loudly."""
    old_commit = "1" * 40
    new_commit = "2" * 40
    old_dir = tmp_path / "runtime" / "opencode-companion" / old_commit / "plugins"
    new_dir = tmp_path / "runtime" / "opencode-companion" / new_commit / "plugins"
    old_dir.mkdir(parents=True)
    new_dir.mkdir(parents=True)

    stale_rpc = {
        "schema": 1,
        "companion_source": {"schema": 1, "repository": "opencode-companion", "commit": old_commit},
        "plugin_dir": str(old_dir),
        "plugins": sorted(s.COMPANION_EXPECTED_PLUGIN_IDS),
        "mcp_fetch_wrapper_source": {"commit": old_commit},
    }
    with patch.object(s, "fetch_plugin_source_rpc", return_value=stale_rpc):
        with pytest.raises(RuntimeError, match="companion_source.commit mismatch"):
            s.verify_active_plugin_source(
                expected_commit=new_commit,
                expected_plugin_dir=new_dir,
                wait_seconds=0.0,
            )

    # Also verify CompanionPluginBundle rolls back partial cleanups and NEVER registers SOURCE_RPC if a child throws.
    bundle_check = f"""
import assert from "node:assert/strict"
const {{ default: Bundle, SOURCE_RPC }} = await import({json.dumps(str(WORKTREE_REPO / "plugins" / "index.ts"))})
let rpcRegistered = false
const events = []
let callCount = 0
const fakeCtx = {{
  rpc: {{
    register: async () => {{ rpcRegistered = true; return {{ dispose: async () => {{ events.push("rpc-dispose") }} }} }},
  }},
  shell: {{ hook: async () => () => {{ events.push("shell-cleanup") }} }},
  permission: {{ hook: async () => () => {{ events.push("perm-cleanup") }} }},
  tool: {{
    hook: async () => {{ callCount++; if (callCount >= 2) throw new Error("synthetic child failure"); return () => {{ events.push("hook-cleanup") }} }},
    transform: async () => () => {{ events.push("tool-transform-cleanup") }},
  }},
  mcp: {{ transform: async () => {{}} }},
  session: {{ hook: async () => () => {{ events.push("session-cleanup") }} }},
  model: {{ list: async () => [] }},
  event: {{ subscribe: () => ({{ [Symbol.asyncIterator]: () => ({{ next: async () => ({{ done: true, value: undefined }}) }}) }}) }},
}}
await assert.rejects(() => Bundle.setup(fakeCtx), /synthetic child failure/)
assert.equal(rpcRegistered, false, "SOURCE_RPC must never register on partial bundle setup")
assert.equal(SOURCE_RPC.id, "opencode-companion.source")
console.log("rollback-ok")
"""
    proc = subprocess.run(["node", "--input-type=module", "-e", bundle_check], capture_output=True, text=True, check=False, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert "rollback-ok" in proc.stdout


def test_install_deletes_owned_legacy_plugins_keeps_foreign_no_sidecar(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cfg_home = tmp_path / "cfg"
    user_home = tmp_path / "user"
    for d in ("config", "agents", "plugins"):
        (repo / d).mkdir(parents=True)
    (cfg_home / "plugins").mkdir(parents=True)
    user_home.mkdir()

    (repo / "config/opencode.json").write_text(json.dumps({"model": "p/m", "plugins": ["/var/lib/opencode-companion/runtime/opencode-companion/" + ("a" * 40) + "/plugins", "/foreign/pkg"]}), encoding="utf-8")
    (repo / "plugins/index.ts").write_text("export default {}\n", encoding="utf-8")

    # Populate all 11 legacy companion files + 1 foreign plugin.
    for fname in s.COMPANION_LEGACY_PLUGIN_FILES:
        (cfg_home / "plugins" / fname).write_text("legacy", encoding="utf-8")
    (cfg_home / "plugins" / "foreign-custom.ts").write_text("keep-me", encoding="utf-8")

    with patch.object(s, "REPO", repo), patch.object(s, "CONFIG_HOME", cfg_home), patch.object(s, "HOME", user_home), \
         patch.object(s, "rendered_agent_bytes",
                      return_value={"sample.md": agent_catalog.MANAGED_AGENT_HEADER.encode("utf-8")
                                    + b"description: 'fixture'\nmode: subagent\n---\nbody\n"}):
        assert s.install_files() is True

    worker_doctrine = prompt_composer.compose("opencode_worker_doctrine", strict=True)["text"]
    quick_doctrine = prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"]
    assert (user_home / "AGENTS.md").read_text(encoding="utf-8") == worker_doctrine
    assert (user_home / ".local/share/opencode-companion/quick-worker/AGENTS.md").read_text(
        encoding="utf-8") == quick_doctrine
    for doctrine in (worker_doctrine, quick_doctrine):
        assert "<!-- @slot:" not in doctrine and "<!-- @end:" not in doctrine
        assert "<!-- opencode-only" not in doctrine and "<!-- worker-only" not in doctrine

    remaining = sorted(p.name for p in (cfg_home / "plugins").iterdir())
    assert remaining == ["foreign-custom.ts"]
    installed_cfg = json.loads((cfg_home / "opencode.json").read_text(encoding="utf-8"))
    assert installed_cfg["plugins"] == ["/foreign/pkg", str((repo / "plugins").resolve())]
    assert not (cfg_home / "companion-install.json").exists()


def test_check_renders_in_memory_and_mutates_zero_tracked_files(tmp_path: Path) -> None:
    """opencode_server --check never writes a tracked checkout file, and agent rendering is pure."""
    repo = tmp_path / "repo"
    cfg_home = tmp_path / "cfg"
    user_home = tmp_path / "user"
    for d in ("config", "agents/prompts", "plugins"):
        (repo / d).mkdir(parents=True)
    cfg_home.mkdir()
    user_home.mkdir()
    (repo / "config/opencode.json").write_text("{}", encoding="utf-8")
    tracked = {"agents/prompts/manager.md": "tracked-manager\n",
               "agents/prompts/manager_gpt/opening.md": "tracked-opening\n"}
    for rel, body in tracked.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body, encoding="utf-8")
    before = {rel: (repo / rel).read_bytes() for rel in tracked}

    rendered = s.rendered_agent_bytes()
    assert rendered and all(name.endswith(".md") and isinstance(raw, bytes) for name, raw in rendered.items())
    assert len(rendered) == len(agent_catalog.opencode_agents())

    with patch.object(s, "REPO", repo), patch.object(s, "CONFIG_HOME", cfg_home), patch.object(s, "HOME", user_home), \
         patch.object(s.fcntl, "flock"), \
         patch.object(s, "probe_candidate_config", return_value=None), \
         patch.object(sys, "argv", ["opencode_server.py", "--check"]):
        assert s.main() == 0

    assert {rel: (repo / rel).read_bytes() for rel in tracked} == before
    assert not (repo / "agents" / "agent").exists()
    assert list(cfg_home.iterdir()) == []


def test_plugin_bridges_use_bound_snapshot(tmp_path: Path) -> None:
    """source-context.ts, delete-guard.ts, and runon-safeguard.ts resolve paths from bound snapshot, never hardcoded REPOSITORY."""
    snap_root, commit = _stage_bound_snapshot_with_plugins(tmp_path)
    manifest = json.loads((snap_root / ".published-source.json").read_text(encoding="utf-8"))
    script = f"""
import assert from "node:assert/strict"
const ctx = await import({json.dumps(str(snap_root / "plugins" / "source-context.ts"))})
assert.equal(ctx.sourceIdentity().commit, {json.dumps(commit)})
assert.equal(ctx.sourceRoot(), {json.dumps(str(snap_root.resolve()))})
assert.equal(ctx.stableEntry("scripts/oc.sh"), {json.dumps(str(Path(manifest["checkout"]) / "scripts" / "oc.sh"))})
console.log("context-ok")
"""
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert "context-ok" in proc.stdout

    # Also verify zero hardcoded REPOSITORY in delete-guard.ts and runon-safeguard.ts.
    for fname in ("delete-guard.ts", "runon-safeguard.ts"):
        text = (WORKTREE_REPO / "plugins" / fname).read_text(encoding="utf-8")
        assert "const REPOSITORY" not in text
        assert "sourceRoot()" in text


def test_mcp_fetch_wrapper_preserves_captured_source(tmp_path: Path) -> None:
    """mcp-fetch-timeout records capturedSource once on install() and does not overwrite across hot-reloads."""
    snap1_root, commit1 = _stage_bound_snapshot_with_plugins(tmp_path / "snap1")
    snap2_root, commit2 = _stage_bound_snapshot_with_plugins(tmp_path / "snap2")
    assert commit1 != commit2

    script = f"""
import assert from "node:assert/strict"
const STATE_KEY = Symbol.for("opencode-companion.mcp-fetch-timeout")
// 1. Legacy untracked pre-fix state without capturedSource reports "legacy_untracked".
const mod1 = await import({json.dumps(str(snap1_root / "plugins" / "mcp-fetch-timeout.ts"))})
globalThis[STATE_KEY] = {{ urls: new Set(), original: globalThis.fetch, hits: 0 }}
assert.equal(mod1.getCapturedFetchSource(), "legacy_untracked")
delete globalThis[STATE_KEY]

// 2. Fresh install from snap1 records commit1.
const stubCtx = {{ tool: {{ hook: async () => {{}} }}, mcp: {{ transform: async () => {{}} }} }}
await mod1.default.setup(stubCtx)
assert.equal(mod1.getCapturedFetchSource().commit, {json.dumps(commit1)})

// 3. Hot-reload from snap2 MUST NOT overwrite capturedSource (stays commit1).
const mod2 = await import({json.dumps(str(snap2_root / "plugins" / "mcp-fetch-timeout.ts"))})
await mod2.default.setup(stubCtx)
assert.equal(mod2.getCapturedFetchSource().commit, {json.dumps(commit1)})
console.log("captured-source-ok")
"""
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert "captured-source-ok" in proc.stdout


def test_oc_upgrade_real_refreshes_while_check_does_not(tmp_path: Path) -> None:
    """oc_upgrade.sh passes --refresh on real upgrade/--rollback and omits --refresh on --check/-h/--help."""
    oc_upgrade_sh = (WORKTREE_REPO / "scripts" / "oc_upgrade.sh").read_text(encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    upgrade = repo / "scripts" / "oc_upgrade.sh"
    upgrade.write_text(oc_upgrade_sh, encoding="utf-8")
    upgrade.chmod(0o755)
    # Stub source_entry.sh to print received argv so we verify exact flags passed by oc_upgrade.sh's prelude.
    stub_entry = repo / "scripts" / "source_entry.sh"
    stub_entry.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    stub_entry.chmod(0o755)

    for args, expect_refresh in (
        ([], True),
        (["--rollback"], True),
        (["--version", "2.4.2"], True),
        (["--check"], False),
        (["--help"], False),
        (["-h"], False),
    ):
        proc = subprocess.run(["/bin/bash", str(upgrade), *args], capture_output=True, text=True, check=False, timeout=10)
        assert proc.returncode == 0, proc.stderr
        argv = proc.stdout.splitlines()
        if expect_refresh:
            assert argv[:3] == ["--refresh", "scripts/oc_upgrade.sh", "--"], (args, argv)
        else:
            assert argv[:2] == ["scripts/oc_upgrade.sh", "--"], (args, argv)
            assert "--refresh" not in argv[:2]
