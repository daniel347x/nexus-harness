"""Real-boundary OpenCode Effect-native directory plugin package, RPC readback, and upgrade tests.

Launches a real throwaway ~/.opencode/bin/opencode (v2.5.1) serve process on isolated HOME and XDG dirs and
an ephemeral port to prove Effect-native directory plugin loading (`{ id, effect(ctx) }`) and live
POST /api/rpc/opencode-companion.source/status attestation without retired plugins or
mcp_fetch_wrapper_source, alongside runScopedJSON -pgid SIGKILL + reap interruption cleanup proofs.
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

EXPECTED_COMPANION_PLUGIN_IDS = frozenset({
    "opencode-companion.anthropic-cache-role",
    "opencode-companion.command-memory-cap",
    "opencode-companion.context-status",
    "opencode-companion.delete-guard",
    "opencode-companion.mcp-fetch-timeout",
    "opencode-companion.openai-usage-tap",
    "opencode-companion.readable-prose",
    "opencode-companion.relay-leg-guard",
    "opencode-companion.runon-safeguard",
    "opencode-companion.tool-output-guard",
    "opencode-companion.turn-failure-notice",
})
RETIRED_PLUGIN_IDS = frozenset({
    "opencode-companion.billing-identity",
    "opencode-companion.retired-conductor-guard",
})


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stage_bound_snapshot_with_plugins(tmp_path: Path) -> tuple[Path, str]:
    """Create a real materialized snapshot containing the worktree's full plugins/ and config/ directories."""
    plugins_dir = WORKTREE_REPO / "plugins"
    config_dir = WORKTREE_REPO / "config"
    extra: dict[str, str | bytes] = {}
    for p in sorted(plugins_dir.iterdir()):
        if p.is_file():
            extra[f"plugins/{p.name}"] = p.read_bytes()
    for p in sorted(config_dir.iterdir()):
        if p.is_file():
            extra[f"config/{p.name}"] = p.read_bytes()
    harness = build_published_source_harness(tmp_path, extra_companion_files=extra)
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    snap = store.select_published("opencode-companion", refresh=False)
    return snap.root, snap.commit


def test_throwaway_opencode_loads_directory_package_and_rpc_reports_commit(tmp_path: Path) -> None:
    """Real ~/.opencode/bin/opencode serve loads Effect-native <snapshot>/plugins and answers source/status RPC."""
    binary = s.BINARY
    if not binary.is_file():
        pytest.skip(f"OpenCode binary not installed at {binary}")

    snap_root, commit = _stage_bound_snapshot_with_plugins(tmp_path)
    plugin_dir = (snap_root / "plugins").resolve()
    cfg_root = tmp_path / "oc-probe"
    oc_cfg = cfg_root / "config" / "opencode"
    oc_cfg.mkdir(parents=True)
    fake_home = cfg_root / "home"
    fake_home.mkdir(parents=True)
    # Minimal valid OpenCode config referencing ONLY the bound directory plugin package (no MCP network deps).
    (oc_cfg / "opencode.json").write_text(
        json.dumps({"plugins": [str(plugin_dir)]}, indent=2) + "\n",
        encoding="utf-8",
    )

    port = _free_port()
    password = secrets.token_urlsafe(24)
    env = dict(
        os.environ,
        HOME=str(fake_home),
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

        # Poll the live RPC directly for the 10 surviving plugins (opencode_server.py is updated in Group 2).
        rpc_deadline = time.monotonic() + 15.0
        rpc = None
        last_err = None
        while time.monotonic() < rpc_deadline:
            try:
                rpc = s.fetch_plugin_source_rpc(base=base, password=password, timeout=5.0)
                break
            except Exception as exc:
                last_err = exc
                time.sleep(0.25)
        if rpc is None:
            pytest.fail(
                f"source/status RPC failed ({last_err}): {log_path.read_text(errors='replace')[-3000:]}"
            )
        assert rpc["schema"] == 1
        assert "mode" not in rpc
        assert "mcp_fetch_wrapper_source" not in rpc
        assert rpc["companion_source"]["commit"] == commit
        assert Path(rpc["plugin_dir"]).resolve() == plugin_dir
        assert set(rpc["plugins"]) == EXPECTED_COMPANION_PLUGIN_IDS
        assert RETIRED_PLUGIN_IDS.isdisjoint(set(rpc["plugins"]))
        assert len(rpc["plugins"]) == len(EXPECTED_COMPANION_PLUGIN_IDS)
        assert isinstance(rpc["pid"], int) and rpc["pid"] > 0
        tfo = rpc.get("turn_failure_observer")
        assert isinstance(tfo, dict), f"missing turn_failure_observer on source/status: {rpc!r}"
        assert set(tfo.keys()) == {"state", "plugin_dir", "owner_count", "last_error"}
        assert tfo["state"] == "observing"
        assert Path(tfo["plugin_dir"]).resolve() == plugin_dir
        assert tfo["owner_count"] >= 1
        assert tfo["last_error"] is None
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_effect_native_bundle_export_rollback_and_run_scoped_json_pgid_kill(tmp_path: Path) -> None:
    """Bundle exports Effect-native { id, effect(ctx) }, rolls back on child failure, and runScopedJSON kills -pgid on interrupt."""
    snap_root, _commit = _stage_bound_snapshot_with_plugins(tmp_path)
    pids_file = tmp_path / "spawned-pids.json"
    bundle_check = f"""
import assert from "node:assert/strict"
import {{ readFileSync }} from "node:fs"
import {{ registerHooks }} from "node:module"

// Minimal test-only Effect 4.1.0 & @opencode/plugin runtime harness (shadows no repo module).
const effectSource = `
class FiberInterrupted extends Error {{ constructor() {{ super("interrupted"); this.name = "FiberInterrupted" }} }}
export const Cause = {{
  fail: (error) => ({{ _tag: "Fail", error }}),
  interrupt: () => ({{ _tag: "Interrupt" }}),
  hasInterruptsOnly: (cause) => cause?._tag === "Interrupt",
  squash: (cause) => cause?._tag === "Fail" ? cause.error : cause,
  pretty: (cause) => String(cause?._tag === "Fail" ? (cause.error?.message ?? cause.error) : cause),
}}
export const Exit = {{
  succeed: (value) => ({{ _tag: "Success", value }}),
  fail: (cause) => ({{ _tag: "Failure", cause }}),
  isSuccess: (exit) => exit?._tag === "Success",
  isFailure: (exit) => exit?._tag === "Failure",
}}
function make(run) {{ return {{ _eff: true, run, pipe(...fns) {{ return fns.reduce((acc, fn) => fn(acc), this) }}, *[Symbol.iterator]() {{ return yield this }} }} }}
export const Effect = {{
  void: make(() => Promise.resolve(undefined)),
  sync: (fn) => make(() => Promise.resolve().then(fn)),
  succeed: (v) => make(() => Promise.resolve(v)),
  fail: (e) => make(() => Promise.reject(e)),
  failCause: (cause) => make(() => Promise.reject(Cause.hasInterruptsOnly(cause) ? new FiberInterrupted() : Cause.squash(cause))),
  promise: (fn) => make(() => Promise.resolve().then(fn)),
  tryPromise: ({{ try: fn, catch: onErr }}) => make((rt) => Promise.resolve().then(() => fn(rt.signal)).catch((e) => Promise.reject(onErr ? onErr(e) : e))),
  context: () => make((rt) => Promise.resolve(rt.context ?? {{}})),
  updateContext: (fn) => (eff) => make((rt) => eff.run({{ ...rt, context: fn(rt.context ?? {{}}) }})),
  logError: () => make(() => Promise.resolve(undefined)),
  map: (fn) => (eff) => make(async (rt) => fn(await eff.run(rt))),
  catch: (fn) => (eff) => make(async (rt) => {{
    try {{ return await eff.run(rt) }} catch (err) {{
      if (err instanceof FiberInterrupted) throw err
      return await fn(err).run(rt)
    }}
  }}),
  catchCause: (fn) => (eff) => make(async (rt) => {{
    try {{ return await eff.run(rt) }} catch (err) {{
      const cause = err instanceof FiberInterrupted ? Cause.interrupt() : Cause.fail(err)
      return await fn(cause).run(rt)
    }}
  }}),
  onExit: (fn) => (eff) => make(async (rt) => {{
    try {{
      const val = await eff.run(rt)
      const c = fn(Exit.succeed(val))
      if (c && c._eff) await c.run({{ ...rt, signal: new AbortController().signal, uninterruptible: true }})
      return val
    }} catch (err) {{
      const cause = err instanceof FiberInterrupted ? Cause.interrupt() : Cause.fail(err)
      const c = fn(Exit.fail(cause))
      if (c && c._eff) await c.run({{ ...rt, signal: new AbortController().signal, uninterruptible: true }})
      throw err
    }}
  }}),
  uninterruptible: (eff) => make((rt) => eff.run({{ ...rt, signal: new AbortController().signal, uninterruptible: true }})),
  callback: (register) => make((rt) => new Promise((resolve, reject) => {{
    let done = false
    const finish = (eff) => {{
      if (done) return
      done = true
      rt.signal?.removeEventListener("abort", onAbort)
      eff.run(rt).then(resolve, reject)
    }}
    const onAbort = () => {{
      if (done) return
      done = true
      reject(new FiberInterrupted())
    }}
    if (rt.signal?.aborted) {{ onAbort(); return }}
    rt.signal?.addEventListener("abort", onAbort, {{ once: true }})
    register(finish)
  }})),
  addFinalizer: (fn) => make(async (rt) => {{
    rt.finalizers.push(() => fn().run({{ ...rt, signal: new AbortController().signal, finalizers: [], uninterruptible: true }}))
  }}),
  forkDetach: (eff) => make(async () => {{
    const controller = new AbortController()
    const promise = eff.run({{ signal: controller.signal, finalizers: [] }}).catch(() => undefined)
    return {{ async interrupt() {{ controller.abort(); try {{ await promise }} catch {{}} }} }}
  }}),
  acquireRelease: (acquire, release) => make(async (rt) => {{
    const resource = await acquire.run({{ ...rt, signal: new AbortController().signal }})
    rt.finalizers.push(() => release(resource).run({{ ...rt, signal: new AbortController().signal, finalizers: [] }}))
    return resource
  }}),
  scoped: (eff) => make(async (rt) => {{
    const finalizers = []
    try {{
      return await eff.run({{ ...rt, finalizers }})
    }} finally {{
      for (let i = finalizers.length - 1; i >= 0; i--) {{
        await finalizers[i]()
      }}
    }}
  }}),
  gen: (fn) => make(async (rt) => {{
    const gen = fn()
    let step = gen.next()
    while (!step.done) {{
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      const yielded = step.value
      if (!yielded || !yielded._eff) throw new TypeError("Effect.gen yielded a non-Effect value")
      const val = await yielded.run(rt)
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      step = gen.next(val)
    }}
    return step.value
  }}),
  runPromise: (eff, opts = {{}}) => eff.run({{ signal: opts.signal ?? new AbortController().signal, finalizers: [] }}),
}}
export const Fiber = {{
  interrupt: (fiber) => make(async () => {{ if (fiber && fiber.interrupt) await fiber.interrupt() }}),
}}
export const Stream = {{
  runForEach: (fn) => (stream) => make(async (rt) => {{
    const iter = stream[Symbol.asyncIterator]()
    while (!rt.signal?.aborted) {{
      const next = await iter.next()
      if (next.done) break
      const eff = fn(next.value)
      if (eff && eff._eff) await eff.run(rt)
    }}
  }}),
}}
`
const pluginEffectSource = `
export const Tool = {{
  Error: class ToolError extends Error {{
    constructor({{ message, error }}) {{
      super(message)
      this._tag = "Tool.Error"
      this.name = "Tool.Error"
      this.error = error
    }}
  }}
}}
`
const adapterSource = `
import {{ Effect }} from "effect"
function adaptCtx(ctx) {{
  const run = (fn) => (...args) => Effect.runPromise(fn(...args))
  const runReg = (fn) => (...args) =>
    Effect.runPromise(fn(...args)).then((reg) =>
      reg && reg.dispose && reg.dispose._eff ? {{ ...reg, dispose: () => Effect.runPromise(reg.dispose) }} : reg,
    )
  return {{
    ...ctx,
    rpc: ctx.rpc && {{ ...ctx.rpc, register: runReg(ctx.rpc.register) }},
    shell: ctx.shell && {{ ...ctx.shell, hook: runReg(ctx.shell.hook) }},
    permission: ctx.permission && {{ ...ctx.permission, hook: runReg(ctx.permission.hook) }},
    tool: ctx.tool && {{ ...ctx.tool, hook: runReg(ctx.tool.hook), transform: runReg(ctx.tool.transform) }},
    mcp: ctx.mcp && {{ ...ctx.mcp, transform: run(ctx.mcp.transform) }},
    session: ctx.session && {{ ...ctx.session, hook: runReg(ctx.session.hook) }},
    model: ctx.model && {{ ...ctx.model, list: run(ctx.model.list) }},
  }}
}}
export function fromPromise(plugin) {{
  return {{
    id: plugin.id,
    effect: (ctx) => Effect.acquireRelease(
      Effect.tryPromise({{ try: () => Promise.resolve(plugin.setup(adaptCtx(ctx))), catch: (e) => e }}),
      (cleanup) => typeof cleanup === "function" ? Effect.promise(() => Promise.resolve(cleanup())) : Effect.void,
    ),
  }}
}}
`
registerHooks({{
  resolve(specifier, context, nextResolve) {{
    if (specifier === "effect") return {{ shortCircuit: true, url: "virtual:effect" }}
    if (specifier === "@opencode/plugin/effect") return {{ shortCircuit: true, url: "virtual:plugin-effect" }}
    if (specifier === "@opencode/plugin/promise/adapter") return {{ shortCircuit: true, url: "virtual:plugin-adapter" }}
    return nextResolve(specifier, context)
  }},
  load(url, context, nextLoad) {{
    if (url === "virtual:effect") return {{ shortCircuit: true, format: "module", source: effectSource }}
    if (url === "virtual:plugin-effect") return {{ shortCircuit: true, format: "module", source: pluginEffectSource }}
    if (url === "virtual:plugin-adapter") return {{ shortCircuit: true, format: "module", source: adapterSource }}
    return nextLoad(url, context)
  }},
}})

const {{ Effect }} = await import("effect")
const {{ default: Bundle, SOURCE_RPC, COMPANION_PLUGIN_IDS, runScopedJSON, opencodeSessionEnv }} = await import({json.dumps(str(snap_root / "plugins" / "index.ts"))})

assert.equal(Bundle.id, "opencode-companion.bundle")
assert.equal(typeof Bundle.effect, "function")
assert.equal(Bundle.setup, undefined)
assert.equal(SOURCE_RPC.id, "opencode-companion.source")
assert.equal(COMPANION_PLUGIN_IDS.length, 11)
assert.equal(COMPANION_PLUGIN_IDS.includes("opencode-companion.turn-failure-notice"), true)
assert.equal(COMPANION_PLUGIN_IDS.includes("opencode-companion.billing-identity"), false)
assert.equal(COMPANION_PLUGIN_IDS.includes("opencode-companion.retired-conductor-guard"), false)

// 1. Rollback: if a child setup fails, SOURCE_RPC never registers and earlier cleanups run in reverse.
// fakeCtx matches real OpenCode v2.5.1's Effect-native Plugin.Context (fromPromise adapts Promise children).
let rpcRegistered = false
let toolHookCount = 0
const fakeCtx = {{
  rpc: {{
    register: (def) => Effect.sync(() => {{
      if (def.id === SOURCE_RPC.id) rpcRegistered = true
      return {{ events: {{ emit: async () => {{}} }}, dispose: Effect.void }}
    }}),
  }},
  shell: {{ hook: () => Effect.succeed({{ dispose: Effect.void }}) }},
  permission: {{ hook: () => Effect.succeed({{ dispose: Effect.void }}) }},
  tool: {{
    hook: () => Effect.gen(function* () {{
      toolHookCount++
      if (toolHookCount >= 2) return yield* Effect.fail(new Error("synthetic child failure"))
      return {{ dispose: Effect.void }}
    }}),
    transform: () => Effect.succeed({{ dispose: Effect.void }}),
  }},
  mcp: {{ transform: () => Effect.void }},
  session: {{ hook: () => Effect.succeed({{ dispose: Effect.void }}) }},
  model: {{ list: () => Effect.succeed([]) }},
  event: {{ subscribe: () => ({{ [Symbol.asyncIterator]: () => ({{ next: async () => ({{ done: true, value: undefined }}) }}) }}) }},
}}
await assert.rejects(() => Effect.runPromise(Effect.scoped(Bundle.effect(fakeCtx))), /synthetic child failure/)
assert.equal(rpcRegistered, false, "SOURCE_RPC must never register on partial bundle failure")

// 1b. Happy path: all 11 plugins (Effect-native guards + turn-failure-notice + Promise children via fromPromise) register cleanly.
let happyRpcRegistered = false
let happyStatusHandler = null
let happyStatusInsideScope = null
let happyToolHooks = 0
const happyCtx = {{
  ...fakeCtx,
  rpc: {{
    register: (def, impl) => Effect.sync(() => {{
      if (def.id === SOURCE_RPC.id) {{
        happyRpcRegistered = true
        happyStatusHandler = impl?.status ?? null
      }}
      return {{ events: {{ emit: async () => {{}} }}, dispose: Effect.void }}
    }}),
  }},
  tool: {{
    hook: () => Effect.sync(() => {{ happyToolHooks++; return {{ dispose: Effect.void }} }}),
    transform: () => Effect.succeed({{ dispose: Effect.void }}),
  }},
}}
await Effect.runPromise(Effect.scoped(Effect.gen(function* () {{
  yield* Bundle.effect(happyCtx)
  if (happyStatusHandler) happyStatusInsideScope = yield* happyStatusHandler()
}})))
assert.equal(happyRpcRegistered, true, "SOURCE_RPC must register when all 11 children succeed")
assert.ok(happyToolHooks >= 5, "all tool-hooking plugins (Effect-native and Promise-adapted) must register")
assert.ok(happyStatusInsideScope && "turn_failure_observer" in happyStatusInsideScope, "SOURCE_RPC status must expose turn_failure_observer")
assert.deepEqual(Object.keys(happyStatusInsideScope.turn_failure_observer).sort(), ["last_error", "owner_count", "plugin_dir", "state"])
assert.equal(happyStatusInsideScope.turn_failure_observer.plugin_dir, happyStatusInsideScope.plugin_dir)

// 2. runScopedJSON: normal JSON success with stdin payload, explicit O21 env forwarding, and visible failures.
const echoed = await Effect.runPromise(
  runScopedJSON(process.execPath, ["-e", "let d=''; process.stdin.on('data',c=>d+=c); process.stdin.on('end',()=>console.log(JSON.stringify({{ got: JSON.parse(d) }})))"], {{ hello: 42 }})
)
assert.deepEqual(echoed, {{ got: {{ hello: 42 }} }})
const cleanEnv = opencodeSessionEnv("ses_o21_bundle", {{
  ...process.env,
  CC_CONTEXT_EXECUTION_ID: "cc-stale",
  CC_CONTEXT_GENERATION: "2",
  CC_CONTEXT_BINDING: "secret",
  AGY_CONTEXT_EXECUTION_ID: "agy-stale",
  AGY_CONTEXT_GENERATION: "1",
  AGY_CONTEXT_BINDING: "secret2",
  OPENCODE_SESSION_ID: "ses_stale",
}})
const seenEnv = await Effect.runPromise(
  runScopedJSON(
    process.execPath,
    ["-e", "console.log(JSON.stringify({{ oc: process.env.OPENCODE_SESSION_ID ?? null, cc: process.env.CC_CONTEXT_EXECUTION_ID ?? null, agy: process.env.AGY_CONTEXT_EXECUTION_ID ?? null }}))"],
    undefined,
    cleanEnv,
  )
)
assert.deepEqual(seenEnv, {{ oc: "ses_o21_bundle", cc: null, agy: null }})
const emptyEnv = opencodeSessionEnv("", cleanEnv)
assert.equal(emptyEnv.OPENCODE_SESSION_ID, undefined)
await assert.rejects(() => Effect.runPromise(runScopedJSON(process.execPath, ["-e", "process.stderr.write('boom'); process.exit(3)"])), /boom/)
await assert.rejects(() => Effect.runPromise(runScopedJSON(process.execPath, ["-e", "console.log('not-json')"])), /invalid JSON/)

// 3. runScopedJSON interruption kills the entire detached process group (-pgid) and reaps child + grandchild.
const pidsFile = {json.dumps(str(pids_file))}
const controller = new AbortController()
const helperScript = `
  python3 -c 'import time; time.sleep(300)' &
  child=$!
  printf '{{"shell_pid":%d,"child_pid":%d}}' "$$" "$child" > "$1"
  wait
`
const running = Effect.runPromise(runScopedJSON("bash", ["-c", helperScript, "_", pidsFile]), {{ signal: controller.signal }})
const waitUntil = Date.now() + 5000
let pids = null
while (Date.now() < waitUntil) {{
  try {{
    const raw = readFileSync(pidsFile, "utf8")
    if (raw.endsWith("}}")) {{ pids = JSON.parse(raw); break }}
  }} catch {{}}
  await new Promise((r) => setTimeout(r, 25))
}}
assert.ok(pids && pids.shell_pid > 0 && pids.child_pid > 0, "spawned child + grandchild pids must be recorded")
controller.abort()
await assert.rejects(() => running, /interrupted/)

// Verify both shell_pid and grandchild child_pid are gone (ESRCH) immediately after finalizer reap.
for (const [label, pid] of [["shell_pid", pids.shell_pid], ["child_pid", pids.child_pid]]) {{
  let alive = true
  const deadline = Date.now() + 2000
  while (Date.now() < deadline) {{
    try {{
      process.kill(pid, 0)
      await new Promise((r) => setTimeout(r, 20))
    }} catch (err) {{
      if (err.code === "ESRCH") {{ alive = false; break }}
      throw err
    }}
  }}
  assert.equal(alive, false, `${{label}} (${{pid}}) must be SIGKILLed and reaped on fiber interrupt`)
}}
console.log("effect-bundle-and-pgid-ok")
"""
    bundle_home = tmp_path / "bundle-home"
    bundle_home.mkdir(parents=True)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", bundle_check],
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ, HOME=str(bundle_home)),
        timeout=25,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "effect-bundle-and-pgid-ok" in proc.stdout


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
        "plugins": sorted(EXPECTED_COMPANION_PLUGIN_IDS),
    }
    with patch.object(s, "COMPANION_EXPECTED_PLUGIN_IDS", EXPECTED_COMPANION_PLUGIN_IDS), \
         patch.object(s, "fetch_plugin_source_rpc", return_value=stale_rpc):
        with pytest.raises(RuntimeError, match="companion_source.commit mismatch"):
            s.verify_active_plugin_source(
                expected_commit=new_commit,
                expected_plugin_dir=new_dir,
            )


def test_install_deletes_owned_legacy_plugins_keeps_foreign_no_sidecar(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cfg_home = tmp_path / "cfg"
    user_home = tmp_path / "user"
    quick_dir = tmp_path / "quick-worker"
    for d in ("config", "agents", "plugins"):
        (repo / d).mkdir(parents=True)
    (cfg_home / "plugins").mkdir(parents=True)
    user_home.mkdir()
    quick_dir.mkdir()

    (repo / "config/opencode.json").write_text(
        json.dumps({"model": "p/m", "plugins": ["/var/lib/opencode-companion/runtime/opencode-companion/" + ("a" * 40) + "/plugins", "/foreign/pkg"]}),
        encoding="utf-8",
    )
    (repo / "plugins/index.ts").write_text("export default {}\n", encoding="utf-8")

    for fname in s.COMPANION_LEGACY_PLUGIN_FILES:
        (cfg_home / "plugins" / fname).write_text("legacy", encoding="utf-8")
    (cfg_home / "plugins" / "foreign-custom.ts").write_text("keep-me", encoding="utf-8")

    with patch.object(s, "REPO", repo), patch.object(s, "CONFIG_HOME", cfg_home), patch.object(s, "HOME", user_home), \
         patch.object(agent_catalog, "QUICK_WORKER_DIR", quick_dir), \
         patch.object(s, "rendered_agent_bytes",
                      return_value={"sample.md": agent_catalog.MANAGED_AGENT_HEADER.encode("utf-8")
                                    + b"description: 'fixture'\nmode: subagent\n---\nbody\n"}):
        assert s.install_files() is True

    worker_doctrine = prompt_composer.compose("opencode_worker_doctrine", strict=True)["text"]
    assert (user_home / "AGENTS.md").read_text(encoding="utf-8") == worker_doctrine
    assert quick_dir.is_dir(), "the shared worker Location directory must remain after installation"
    assert not (quick_dir / "AGENTS.md").exists(), "the retired managed quick carrier must not be installed"
    assert not (user_home / ".local/share/opencode-companion/quick-worker/AGENTS.md").exists()
    assert "<!-- @slot:" not in worker_doctrine and "<!-- @end:" not in worker_doctrine
    assert "<!-- opencode-only" not in worker_doctrine and "<!-- worker-only" not in worker_doctrine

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

    for fname in ("delete-guard.ts", "runon-safeguard.ts"):
        text = (WORKTREE_REPO / "plugins" / fname).read_text(encoding="utf-8")
        assert "const REPOSITORY" not in text
        assert "sourceRoot()" in text


def test_oc_upgrade_real_refreshes_while_check_does_not(tmp_path: Path) -> None:
    """oc_upgrade.sh passes --refresh on real upgrade/--rollback and omits --refresh on --check/-h/--help."""
    oc_upgrade_sh = (WORKTREE_REPO / "scripts" / "oc_upgrade.sh").read_text(encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    upgrade = repo / "scripts" / "oc_upgrade.sh"
    upgrade.write_text(oc_upgrade_sh, encoding="utf-8")
    upgrade.chmod(0o755)
    prelude_src = WORKTREE_REPO / "scripts" / "_published_source_prelude.sh"
    if prelude_src.is_file():
        prelude_dst = repo / "scripts" / "_published_source_prelude.sh"
        prelude_dst.write_text(prelude_src.read_text(encoding="utf-8"), encoding="utf-8")
        prelude_dst.chmod(0o755)
    stub_entry = repo / "scripts" / "source_entry.sh"
    stub_entry.write_text(
        "#!/usr/bin/env bash\n"
        "if [ \"${1:-}\" = \"--read-mode\" ]; then echo checkout_local; exit 0; fi\n"
        "printf '%s\\n' \"$@\"\n",
        encoding="utf-8",
    )
    stub_entry.chmod(0o755)

    for args in ([], ["--rollback"], ["--version", "2.4.2"]):
        proc = subprocess.run(["/bin/bash", str(upgrade), *args], capture_output=True, text=True, check=False, timeout=10)
        assert proc.returncode == 0, proc.stderr
        argv = proc.stdout.splitlines()
        assert argv[:3] == ["--refresh", "scripts/oc_upgrade.sh", "--"], (args, argv)

    for args in (["--help"], ["-h"]):
        proc = subprocess.run(["/bin/bash", str(upgrade), *args], capture_output=True, text=True, check=False, timeout=10)
        assert proc.returncode == 0, proc.stderr
        assert "--refresh" not in proc.stdout

    # Also verify --check sets OPC_PRELUDE_SKIP=1 so it never triggers --refresh.
    prelude_only = oc_upgrade_sh.split('if [ -f "$REPO/scripts/_published_source_prelude.sh" ]')[0]
    probe = repo / "scripts" / "probe_check_skip.sh"
    probe.write_text(prelude_only + 'printf "refresh=%s skip=%s\\n" "$OPC_PRELUDE_REFRESH" "$OPC_PRELUDE_SKIP"\n', encoding="utf-8")
    probe.chmod(0o755)
    proc = subprocess.run(["/bin/bash", str(probe), "--check"], capture_output=True, text=True, check=False, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "refresh=1 skip=1"
