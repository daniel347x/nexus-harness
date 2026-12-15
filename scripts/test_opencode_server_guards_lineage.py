"""Locked Unit 3 Group 1 (plugins/** + delete_guard*.py) contract tests (packet-u3i).

Every test runs strictly under tmp_path with zero live server, proxy, daemon, or $HOME state touches.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
WORKTREE_REPO = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from test_published_source_fixture import write_bound_snapshot_manifest  # noqa: E402


def _stage_bound_view(
    tmp_path: Path,
    *,
    write_manifest: bool = True,
    config_overrides: dict[str, object] | None = None,
) -> Path:
    """Create a real tmp_path snapshot view pointing at this worktree's plugins/ and config/."""
    view = tmp_path / "bound-view"
    plugins_dir = view / "plugins"
    config_dir = view / "config"
    plugins_dir.mkdir(parents=True)
    config_dir.mkdir(parents=True)

    for src in sorted((WORKTREE_REPO / "plugins").iterdir()):
        if src.is_file():
            shutil.copy2(src, plugins_dir / src.name)
    for src in sorted((WORKTREE_REPO / "config").iterdir()):
        if src.is_file():
            shutil.copy2(src, config_dir / src.name)
    if config_overrides:
        for name, value in config_overrides.items():
            target = config_dir / name
            if value is None:
                target.unlink(missing_ok=True)
            elif isinstance(value, str):
                target.write_text(value, encoding="utf-8")
            else:
                target.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.symlink(WORKTREE_REPO / "scripts", view / "scripts")
    if write_manifest:
        write_bound_snapshot_manifest(view, checkout=WORKTREE_REPO)
    return view


def _run_node(script: str, *, env: dict[str, str] | None = None, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    run_env = dict(os.environ)
    if env:
        run_env.update(env)
    return subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
        env=run_env,
        timeout=timeout,
    )


def test_source_context_refuses_unreadable_manifest(tmp_path: Path) -> None:
    """source-context.ts refuses loudly on missing, malformed, or root-mismatched .published-source.json."""
    # 1. Missing manifest at module load refuses loudly (no PARENT_ROOT fallback).
    missing_view = _stage_bound_view(tmp_path / "missing", write_manifest=False)
    proc = _run_node(f"await import({json.dumps(str(missing_view / 'plugins' / 'source-context.ts'))})")
    assert proc.returncode != 0
    assert "cannot read published-source manifest" in proc.stderr

    # 2. Malformed JSON manifest at module load refuses loudly.
    bad_json_view = _stage_bound_view(tmp_path / "bad-json", write_manifest=False)
    (bad_json_view / ".published-source.json").write_text("{not-json", encoding="utf-8")
    proc = _run_node(f"await import({json.dumps(str(bad_json_view / 'plugins' / 'source-context.ts'))})")
    assert proc.returncode != 0
    assert "malformed JSON" in proc.stderr

    # 3. Root-mismatched manifest refuses loudly.
    wrong_root_view = _stage_bound_view(tmp_path / "wrong-root", write_manifest=False)
    manifest = write_bound_snapshot_manifest(wrong_root_view, checkout=WORKTREE_REPO)
    other_dir = tmp_path / "other-root"
    other_dir.mkdir()
    manifest["root"] = str(other_dir.resolve())
    (wrong_root_view / ".published-source.json").write_text(json.dumps(manifest), encoding="utf-8")
    proc = _run_node(f"await import({json.dumps(str(wrong_root_view / 'plugins' / 'source-context.ts'))})")
    assert proc.returncode != 0
    assert "does not match expected root" in proc.stderr

    # 4. Valid manifest loads cleanly and loadSourceIdentity rejects invalid schema/commit explicitly.
    good_view = _stage_bound_view(tmp_path / "good", write_manifest=True)
    bad_schema = tmp_path / "bad-schema.json"
    bad_schema.write_text(json.dumps({**manifest, "schema": 99}), encoding="utf-8")
    check = f"""
import assert from "node:assert/strict"
const mod = await import({json.dumps(str(good_view / "plugins" / "source-context.ts"))})
assert.equal(mod.sourceRoot(), {json.dumps(str(good_view.resolve()))})
assert.equal(mod.sourceIdentity().schema, 1)
assert.throws(() => mod.loadSourceIdentity({json.dumps(str(bad_schema))}, {json.dumps(str(good_view.resolve()))}), /schema must be 1/)
console.log("source-context-ok")
"""
    proc = _run_node(check)
    assert proc.returncode == 0, proc.stderr
    assert "source-context-ok" in proc.stdout


def test_anthropic_cache_role_agent_only_no_metadata(tmp_path: Path) -> None:
    """anthropic-cache-role.ts stamps x-oc-agent solely from event.agent, with zero session.metadata or cache."""
    # Strip lifetime_class_header from proxy_wire_contract.json (matching Group 2's parallel removal).
    wire = json.loads((WORKTREE_REPO / "config" / "proxy_wire_contract.json").read_text(encoding="utf-8"))
    wire.pop("lifetime_class_header", None)
    wire["legacy_strip_headers"] = []
    view = _stage_bound_view(tmp_path, config_overrides={"proxy_wire_contract.json": wire})

    script = f"""
import assert from "node:assert/strict"
const mod = await import({json.dumps(str(view / "plugins" / "anthropic-cache-role.ts"))})
assert.equal(mod.AGENT_HEADER, "x-oc-agent")
assert.equal(mod.LIFETIME_CLASS_HEADER, undefined)
assert.equal(mod.resetLifetimeClassCache, undefined)

let sessionGetCalled = false
const hooks = {{}}
const fakeCtx = {{
  session: {{
    get: async () => {{ sessionGetCalled = true; throw new Error("must not call session.get") }},
    hook: async (name, cb, opts) => {{ hooks[name] = {{ cb, opts }} }},
  }},
}}
await mod.default.setup(fakeCtx)
assert.equal(hooks["model.request"].opts.providerID, "anthropic")

// 1. Proxied Anthropic request with event.agent stamps x-oc-agent.
const proxied = {{ model: {{ providerID: "anthropic" }}, baseURL: "http://127.0.0.1:4097/v1", agent: "conductor", headers: {{}} }}
hooks["model.request"].cb(proxied)
assert.deepEqual(proxied.headers, {{ "x-oc-agent": "conductor" }})
assert.equal(sessionGetCalled, false)

// 2. Absent or blank event.agent omits the header.
const noAgent = {{ model: {{ providerID: "anthropic" }}, baseURL: "http://127.0.0.1:4097/v1", agent: "   ", headers: {{}} }}
hooks["model.request"].cb(noAgent)
assert.deepEqual(noAgent.headers, {{}})

// 3. Direct provider URL is never stamped.
const direct = {{ model: {{ providerID: "anthropic" }}, baseURL: "https://api.anthropic.com/v1", agent: "manager", headers: {{}} }}
hooks["model.request"].cb(direct)
assert.deepEqual(direct.headers, {{}})

// 4. Non-Anthropic request is untouched.
const openai = {{ model: {{ providerID: "openai" }}, baseURL: "http://127.0.0.1:4097/openai/v1", agent: "manager", headers: {{}} }}
hooks["model.request"].cb(openai)
assert.deepEqual(openai.headers, {{}})

// 5. Malformed baseURL propagates visibly (zero fail-open catch).
assert.throws(() => hooks["model.request"].cb({{ model: {{ providerID: "anthropic" }}, baseURL: ":::not-a-url", agent: "manager", headers: {{}} }}), TypeError)
console.log("anthropic-cache-role-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, proc.stderr
    assert "anthropic-cache-role-ok" in proc.stdout


def test_companion_schema_no_probe_proxy_env_or_swallow(tmp_path: Path) -> None:
    """companion-schema.ts ignores ambient proxy env overrides, propagates malformed URLs, and drops deleted loaders."""
    wire = json.loads((WORKTREE_REPO / "config" / "proxy_wire_contract.json").read_text(encoding="utf-8"))
    wire.pop("lifetime_class_header", None)
    wire.pop("legacy_strip_headers", None)
    view = _stage_bound_view(tmp_path, config_overrides={"proxy_wire_contract.json": wire})

    script = f"""
import assert from "node:assert/strict"
const schema = await import({json.dumps(str(view / "plugins" / "companion-schema.ts"))})
assert.equal(schema.loadSessionMetadataSchema, undefined)
assert.equal(schema.billedProviders, undefined)
const providers = schema.loadAllocatorProviders()
assert.equal(providers.billedProviders, undefined)

// Ambient proxy env overrides are ignored; config/transport_routes.json (4097) is the sole truth.
assert.equal(schema.isProxyUrl("http://127.0.0.1:4097/v1"), true)
assert.equal(schema.isProxyUrl("http://127.0.0.1:5999/v1"), false)
assert.equal(schema.isProxyUrl("http://127.0.0.1:5998/v1"), false)
assert.equal(schema.isProxyUrl("http://127.0.0.1:5997/v1"), false)
assert.equal(schema.isProxyUrl(""), false)
assert.equal(schema.isProxyUrl(undefined), false)
// Malformed URL string propagates TypeError visibly (no catch {{ return false }}).
assert.throws(() => schema.isProxyUrl("not a url"), TypeError)

// loadProxyWireContract succeeds without lifetime_class_header or legacy_strip_headers.
const loadedWire = schema.loadProxyWireContract()
assert.equal(loadedWire.schema, "proxy-wire-contract/1")

// Verify C1 sibling plugins propagate errors visibly and drop ambient overrides / session.get recovery.
const memCap = await import({json.dumps(str(view / "plugins" / "command-memory-cap.ts"))})
let shellHook
await memCap.setupCommandMemoryCap({{ location: {{}}, shell: {{ hook: async (_n, cb) => {{ shellHook = cb }} }} }}, {json.dumps(str(tmp_path / "missing-shims"))})
assert.throws(() => shellHook({{ shell: "/bin/bash", env: {{}} }}), /ENOENT/)

const prose = await import({json.dumps(str(view / "plugins" / "readable-prose.ts"))})
const proseHooks = []
const warns = []
const origWarn = console.warn
console.warn = (m) => warns.push(String(m))
try {{
  await prose.default.setup({{
    model: {{ list: async () => {{ throw new Error("catalog down") }} }},
    session: {{ hook: async (_n, cb) => {{ proseHooks.push(cb) }} }},
  }})
  const ev = {{ model: {{ providerID: "openai", id: "gpt-6.1-sol" }}, system: [], messages: [{{ role: "user", content: [{{ type: "text", text: "hi" }}] }}], options: {{}} }}
  for (const cb of proseHooks) cb(ev)
  assert.equal(ev.system.length, 0, "rule must be skipped when ctx.model.list() failed")
  assert.ok(warns.some((w) => w.includes("catalog down")), "model.list failure must be logged visibly")
}} finally {{
  console.warn = origWarn
}}

const stub = await import({json.dumps(str(view / "plugins" / "tool-output-stub.ts"))})
let afterHook
await stub.setupToolOutputStub({{ tool: {{ hook: async (_n, cb) => {{ afterHook = cb }} }} }}, {{
  limit: 5,
  save: () => {{ throw new Error("disk full") }},
}})
assert.throws(() => afterHook({{ status: "completed", tool: "shell", input: {{}}, result: {{ content: [{{ type: "text", text: "1234567890" }}] }} }}), /disk full/)
assert.throws(() => stub.guardBackgroundShells({{
  messages: [{{ role: "user", metadata: {{ source: "shell", state: "completed", exit: 0 }}, content: [{{ type: "text", text: "1234567890" }}] }}],
}}, {{ limit: 5, save: () => {{ throw new Error("bg disk full") }} }}), /bg disk full/)

const tap = await import({json.dumps(str(view / "plugins" / "openai-usage-tap.ts"))})
assert.equal(tap.DEFAULT_NATIVE_ROOT.includes(".local/state/opencode-companion/stream-native"), true)
console.log("companion-schema-and-c1-plugins-ok")
"""
    proc = _run_node(
        script,
        env={
            "OPENCODE_PROBE_PROXY_URL": "http://127.0.0.1:5999",
            "OC_PROXY_URL": "http://127.0.0.1:5998",
            "OC_PROXY_PORT": "5997",
            "OC_STREAM_NATIVE_ROOT": str(tmp_path / "env-override"),
            "XDG_STATE_HOME": str(tmp_path / "xdg-override"),
        },
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "companion-schema-and-c1-plugins-ok" in proc.stdout
