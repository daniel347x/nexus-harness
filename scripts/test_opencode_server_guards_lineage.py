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


def test_source_context_checkout_local_null_pair_and_strict_published(tmp_path: Path) -> None:
    """source-context.ts accepts paired null commit/tree strictly in checkout_local mode while keeping published 40-hex strict."""
    # 1. mode="checkout_local" with commit=null, tree=null loads cleanly.
    local_view = _stage_bound_view(tmp_path / "local-null", write_manifest=False)
    base_manifest = {
        "schema": 1,
        "repository": "opencode-companion",
        "remote": "origin",
        "branch": "main",
        "commit": None,
        "tree": None,
        "root": str(local_view.resolve()),
        "checkout": str(WORKTREE_REPO.resolve()),
        "mode": "checkout_local",
    }
    (local_view / ".published-source.json").write_text(json.dumps(base_manifest), encoding="utf-8")
    check = f"""
import assert from "node:assert/strict"
const mod = await import({json.dumps(str(local_view / "plugins" / "source-context.ts"))})
const ident = mod.sourceIdentity()
assert.equal(ident.mode, "checkout_local")
assert.equal(ident.commit, null)
assert.equal(ident.tree, null)
assert.equal(mod.sourceRoot(), {json.dumps(str(local_view.resolve()))})
console.log("checkout-local-null-ok")
"""
    proc = _run_node(check)
    assert proc.returncode == 0, proc.stderr
    assert "checkout-local-null-ok" in proc.stdout

    # 2. mode="published" with commit=null, tree=null still fails closed at module load.
    pub_null_view = _stage_bound_view(tmp_path / "pub-null", write_manifest=False)
    (pub_null_view / ".published-source.json").write_text(
        json.dumps({**base_manifest, "root": str(pub_null_view.resolve()), "mode": "published"}),
        encoding="utf-8",
    )
    proc = _run_node(f"await import({json.dumps(str(pub_null_view / 'plugins' / 'source-context.ts'))})")
    assert proc.returncode != 0
    assert "commit must be a 40-hex SHA" in proc.stderr

    # 3. mode="checkout_local" with mixed null/hash still fails closed at module load.
    mixed_view = _stage_bound_view(tmp_path / "mixed-null", write_manifest=False)
    (mixed_view / ".published-source.json").write_text(
        json.dumps({**base_manifest, "root": str(mixed_view.resolve()), "tree": "b" * 40}),
        encoding="utf-8",
    )
    proc = _run_node(f"await import({json.dumps(str(mixed_view / 'plugins' / 'source-context.ts'))})")
    assert proc.returncode != 0
    assert "source-context:" in proc.stderr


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


# ----------------------------------------------------------------------------
# C2: plugins/relay-leg-guard.ts + plugins/companion-schema.ts (Desk D-642 (2) I-15 + U3H-T1)
# ----------------------------------------------------------------------------

_EFFECT_NODE_PRELUDE = """
import assert from "node:assert/strict"
import { registerHooks } from "node:module"

const effectSource = `
class FiberInterrupted extends Error { constructor() { super("interrupted"); this.name = "FiberInterrupted" } }
function make(run) {
  return {
    _eff: true,
    run,
    pipe(...fns) { return fns.reduce((acc, fn) => fn(acc), this) },
    *[Symbol.iterator]() { return yield this },
  }
}
export const Effect = {
  void: make(() => Promise.resolve(undefined)),
  sync: (fn) => make(() => Promise.resolve().then(fn)),
  succeed: (v) => make(() => Promise.resolve(v)),
  fail: (e) => make(() => Promise.reject(e)),
  promise: (fn) => make(() => Promise.resolve().then(fn)),
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) =>
    Promise.resolve().then(() => fn(rt.signal)).catch((e) => Promise.reject(onErr ? onErr(e) : e)),
  ),
  map: (fn) => (eff) => make(async (rt) => fn(await eff.run(rt))),
  flatMap: (fn) => (eff) => make(async (rt) => (await fn(await eff.run(rt))).run(rt)),
  catch: (fn) => (eff) => make(async (rt) => {
    try { return await eff.run(rt) } catch (err) {
      if (err instanceof FiberInterrupted) throw err
      return await fn(err).run(rt)
    }
  }),
  uninterruptible: (eff) => make((rt) => eff.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })),
  callback: (register) => make((rt) => new Promise((resolve, reject) => {
    let done = false
    const finish = (eff) => {
      if (done) return
      done = true
      rt.signal?.removeEventListener("abort", onAbort)
      eff.run(rt).then(resolve, reject)
    }
    const onAbort = () => {
      if (done) return
      done = true
      reject(new FiberInterrupted())
    }
    if (rt.signal?.aborted) { onAbort(); return }
    rt.signal?.addEventListener("abort", onAbort, { once: true })
    register(finish)
  })),
  acquireRelease: (acquire, release) => make(async (rt) => {
    const resource = await acquire.run({ ...rt, signal: new AbortController().signal })
    rt.finalizers.push(() => release(resource).run({ ...rt, signal: new AbortController().signal, finalizers: [] }))
    return resource
  }),
  scoped: (eff) => make(async (rt) => {
    const finalizers = []
    try { return await eff.run({ ...rt, finalizers }) } finally {
      for (let i = finalizers.length - 1; i >= 0; i--) await finalizers[i]()
    }
  }),
  gen: (fn) => make(async (rt) => {
    const gen = fn()
    let step = gen.next()
    while (!step.done) {
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      const yielded = step.value
      if (!yielded || !yielded._eff) throw new TypeError("Effect.gen yielded a non-Effect value")
      const val = await yielded.run(rt)
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      step = gen.next(val)
    }
    return step.value
  }),
  runPromise: (eff, opts = {}) => eff.run({ signal: opts.signal ?? new AbortController().signal, finalizers: [] }),
}
`
const pluginEffectSource = `
export const Tool = {
  Error: class ToolError extends Error {
    constructor({ message, error } = {}) {
      super(message)
      this._tag = "Tool.Error"
      this.name = "Tool.Error"
      this.error = error
    }
  },
}
`
const adapterSource = `
import { Effect } from "effect"
export function fromPromise(plugin) {
  return {
    id: plugin.id,
    effect: (ctx) => Effect.acquireRelease(
      Effect.promise(() => Promise.resolve(plugin.setup(ctx))),
      (cleanup) => typeof cleanup === "function" ? Effect.promise(() => Promise.resolve(cleanup())) : Effect.void,
    ),
  }
}
`
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "effect") return { shortCircuit: true, url: "virtual:effect" }
    if (specifier === "@opencode/plugin/effect") return { shortCircuit: true, url: "virtual:plugin-effect" }
    if (specifier === "@opencode/plugin/promise/adapter") return { shortCircuit: true, url: "virtual:plugin-adapter" }
    return nextResolve(specifier, context)
  },
  load(url, context, nextLoad) {
    if (url === "virtual:effect") return { shortCircuit: true, format: "module", source: effectSource }
    if (url === "virtual:plugin-effect") return { shortCircuit: true, format: "module", source: pluginEffectSource }
    if (url === "virtual:plugin-adapter") return { shortCircuit: true, format: "module", source: adapterSource }
    return nextLoad(url, context)
  },
})
const { Effect } = await import("effect")
const { Tool } = await import("@opencode/plugin/effect")
"""


def _build_temp_room_db(
    tmp_path: Path,
    *,
    sessions: list[tuple[str, str, str | None]],
    relay_series: list[tuple[str, str, str | None]] = (),
    relay_legs: list[tuple[str, int, str, str]] = (),
) -> tuple[Path, Path, Path]:
    """Create a real tmp_path EngineStore with Room + relay schemas and a logging oc.sh wrapper pinned to --db."""
    from engine.relay import schema as relay_schema
    from engine.state import schema as state_schema
    from engine.store import Store as EngineStore

    db_path = tmp_path / "engine.sqlite3"
    store = EngineStore.open(db_path, create=True)
    try:
        state_schema.ensure(store)
        relay_schema.ensure(store)
        with store.write("state") as tx:
            for sid, role, socket in sessions:
                tx.execute(
                    "INSERT INTO sessions (id, engine, program, socket, parent, role, holds_seat, covered_seq, close_on_done) "
                    "VALUES (?, 'opencode', '[ap:T9Z3NQ]', ?, NULL, ?, 0, 0, 0)",
                    (sid, socket, role),
                )
        with store.write("relay") as tx:
            for series_ap, worktree, scratch in relay_series:
                tx.execute(
                    "INSERT INTO relay_series "
                    "(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, worktree_path, scratch_path, state, started_at, updated_at) "
                    "VALUES (?, '[ap:T9Z3NQ]', '[ap:P10001]', '00', ?, ?, 'running', 1.0, 1.0)",
                    (series_ap, worktree, scratch),
                )
            for series_ap, leg_num, socket_ap, session_id in relay_legs:
                tx.execute(
                    "INSERT INTO relay_legs "
                    "(series_ap, leg_num, phase, role, socket_ap, session_id, status, started_at) "
                    "VALUES (?, ?, 'build', 'implementer', ?, ?, 'running', 1.0)",
                    (series_ap, leg_num, socket_ap, session_id),
                )
    finally:
        store.close()

    calls_log = tmp_path / "room-calls.log"
    oc_sh = tmp_path / "oc-wrapper.sh"
    oc_sh.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> {json.dumps(str(calls_log))}\n'
        'if [ "$1" = "room" ]; then shift; fi\n'
        f'exec {json.dumps(sys.executable)} {json.dumps(str(SCRIPTS_DIR / "oc_room.py"))} "$@" --db {json.dumps(str(db_path))}\n',
        encoding="utf-8",
    )
    oc_sh.chmod(0o755)
    return db_path, oc_sh, calls_log


def test_parent_chain_one_call(tmp_path: Path) -> None:
    """relay-leg-guard gathers parentID chain nearest-first and makes ONE oc.sh room relay roots --chain call via runScopedJSON."""
    worktree = str((tmp_path / "wt").resolve())
    scratch = str((tmp_path / "scratch").resolve())
    (tmp_path / "wt").mkdir()
    (tmp_path / "scratch").mkdir()
    _db, oc_sh, calls_log = _build_temp_room_db(
        tmp_path,
        sessions=[("ses_leg", "relay-leg", "[ap:LEG001]")],
        relay_series=[("[ap:SER001]", worktree, scratch)],
        relay_legs=[("[ap:SER001]", 1, "[ap:LEG001]", "ses_leg")],
    )
    view = _stage_bound_view(tmp_path)
    script = _EFFECT_NODE_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "relay-leg-guard.ts"))})
const hooks = {{}}
const sessions = {{
  ses_leaf: {{ id: "ses_leaf", parentID: "ses_mid" }},
  ses_mid: {{ id: "ses_mid", parentID: "ses_leg" }},
  ses_leg: {{ id: "ses_leg" }},
}}
const ctx = {{
  location: {{ directory: {json.dumps(worktree)} }},
  session: {{ get: ({{ sessionID }}) => Effect.succeed(sessions[sessionID]) }},
  tool: {{ hook: (name, cb) => {{ hooks[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctx, {{ ocSh: {json.dumps(str(oc_sh))} }}))

// One shell call with a root-scoped recursive rm inside worktree -> ONE Room call, allowed.
await Effect.runPromise(hooks["execute.before"]({{
  tool: "shell", sessionID: "ses_leaf", id: "call_1", messageID: "m1", input: {{ command: "rm -rf ./tmp-sub" }},
}}))
// Second shell call outside worktree -> ONE Room call, rejected directly with Tool.Error (nested call id too).
let err
try {{
  await Effect.runPromise(hooks["execute.before"]({{
    tool: "shell", sessionID: "ses_leaf", id: "call_nested_2", messageID: "m1", input: {{ command: "rm -rf /outside" }},
  }}))
}} catch (e) {{ err = e }}
assert.ok(err instanceof Tool.Error)
assert.match(err.message, /recursive rm outside the worktree and scratch roots refused/)
console.log("parent-chain-one-call-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "parent-chain-one-call-ok" in proc.stdout
    logged = calls_log.read_text(encoding="utf-8").splitlines()
    assert logged == [
        "room relay roots --chain ses_leaf,ses_mid,ses_leg --json",
        "room relay roots --chain ses_leaf,ses_mid,ses_leg --json",
    ]


def test_no_row_is_outside_coverage(tmp_path: Path) -> None:
    """no_row (found: false from Room) is outside coverage, never 'not ours' or refused."""
    _db, oc_sh, _log = _build_temp_room_db(tmp_path, sessions=[])
    view = _stage_bound_view(tmp_path)
    script = _EFFECT_NODE_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "relay-leg-guard.ts"))})
const hooks = {{}}
const ctx = {{
  location: {{ directory: "/work/tree" }},
  session: {{
    get: ({{ sessionID }}) => Effect.succeed({{
      id: sessionID,
      metadata: {{ launcher: "oc_relay", row: "IMPL.primary", kind: "seat" }},
    }}),
  }},
  tool: {{ hook: (name, cb) => {{ hooks[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctx, {{ ocSh: {json.dumps(str(oc_sh))} }}))
const scope = await Effect.runPromise(mod.relayScope(ctx, "ses_unrowed", {{ ocSh: {json.dumps(str(oc_sh))} }}))
assert.equal(scope.status, "outside")
await Effect.runPromise(hooks["execute.before"]({{
  tool: "shell", sessionID: "ses_unrowed", id: "call_1", messageID: "m1", input: {{ command: "opencode service restart" }},
}}))
console.log("no-row-outside-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "no-row-outside-ok" in proc.stdout


def test_unknown_coverage_refuses(tmp_path: Path) -> None:
    """unknown_coverage / not_known / broken Room DB / session.get failure / cycle all fail closed with Tool.Error."""
    corrupt_db = tmp_path / "corrupt.sqlite3"
    corrupt_db.write_bytes(b"not-a-sqlite-database")
    oc_sh = tmp_path / "oc-corrupt.sh"
    oc_sh.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "room" ]; then shift; fi\n'
        f'exec {json.dumps(sys.executable)} {json.dumps(str(SCRIPTS_DIR / "oc_room.py"))} "$@" --db {json.dumps(str(corrupt_db))}\n',
        encoding="utf-8",
    )
    oc_sh.chmod(0o755)
    view = _stage_bound_view(tmp_path)
    script = _EFFECT_NODE_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "relay-leg-guard.ts"))})
const hooks = {{}}
const ctx = {{
  location: {{ directory: "/work/tree" }},
  session: {{ get: ({{ sessionID }}) => Effect.succeed({{ id: sessionID }}) }},
  tool: {{ hook: (name, cb) => {{ hooks[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
// 1. Real oc_room.py against a corrupt DB exits 5 (unknown_coverage) -> Tool.Error.
await Effect.runPromise(mod.default.effect(ctx, {{ ocSh: {json.dumps(str(oc_sh))} }}))
let err1
try {{
  await Effect.runPromise(hooks["execute.before"]({{
    tool: "shell", sessionID: "ses_1", id: "call_1", messageID: "m1", input: {{ command: "ls" }},
  }}))
}} catch (e) {{ err1 = e }}
assert.ok(err1 instanceof Tool.Error)
assert.match(err1.message, /cannot verify relay scope/)

// 2. Explicit not_known answer -> Tool.Error naming not_known.
const hooks2 = {{}}
const ctx2 = {{
  location: {{ directory: "/work/tree" }},
  session: {{ get: ({{ sessionID }}) => Effect.succeed({{ id: sessionID }}) }},
  tool: {{ hook: (name, cb) => {{ hooks2[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctx2, {{
  run: () => Effect.succeed({{ ok: false, code: "not_known", message: "coverage is not known" }}),
}}))
let err2
try {{
  await Effect.runPromise(hooks2["execute.before"]({{
    tool: "shell", sessionID: "ses_1", id: "call_2", messageID: "m1", input: {{ command: "pwd" }},
  }}))
}} catch (e) {{ err2 = e }}
assert.ok(err2 instanceof Tool.Error)
assert.match(err2.message, /not_known/)

// 3. Cycle in parentID -> Tool.Error naming cycle.
const hooks3 = {{}}
const ctx3 = {{
  location: {{ directory: "/work/tree" }},
  session: {{ get: ({{ sessionID }}) => Effect.succeed({{ id: sessionID, parentID: sessionID === "ses_a" ? "ses_b" : "ses_a" }}) }},
  tool: {{ hook: (name, cb) => {{ hooks3[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctx3, {{ run: () => Effect.succeed({{ ok: true, data: {{ found: false }} }}) }}))
let err3
try {{
  await Effect.runPromise(hooks3["execute.before"]({{
    tool: "shell", sessionID: "ses_a", id: "call_3", messageID: "m1", input: {{ command: "pwd" }},
  }}))
}} catch (e) {{ err3 = e }}
assert.ok(err3 instanceof Tool.Error)
assert.match(err3.message, /cycle/)
console.log("unknown-coverage-refuses-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "unknown-coverage-refuses-ok" in proc.stdout


def test_relay_leg_by_role_only(tmp_path: Path) -> None:
    """Only a first rowed session with role='relay-leg' enters relay coverage; worker/conductor/auditor stay outside."""
    worktree = str((tmp_path / "wt").resolve())
    (tmp_path / "wt").mkdir()
    _db, oc_sh, _log = _build_temp_room_db(
        tmp_path,
        sessions=[
            ("ses_leg", "relay-leg", "[ap:LEG002]"),
            ("ses_audit", "relay-audit", "[ap:AUD001]"),
            ("ses_worker", "worker", "[ap:WRK001]"),
            ("ses_cond", "conductor", "[ap:CND001]"),
        ],
        relay_series=[("[ap:SER002]", worktree, None)],
        relay_legs=[("[ap:SER002]", 1, "[ap:LEG002]", "ses_leg")],
    )
    view = _stage_bound_view(tmp_path)
    script = _EFFECT_NODE_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "relay-leg-guard.ts"))})
const sessions = {{
  ses_leg: {{ id: "ses_leg", parentID: "ses_cond" }},
  ses_leg_helper: {{ id: "ses_leg_helper", parentID: "ses_leg" }},
  ses_audit: {{ id: "ses_audit", parentID: "ses_cond", metadata: {{ launcher: "oc_relay", row: "IMPL.primary" }} }},
  ses_worker: {{ id: "ses_worker", parentID: "ses_cond", metadata: {{ launcher: "oc_relay", row: "IMPL.primary" }} }},
  ses_cond: {{ id: "ses_cond" }},
  ses_worker_under_leg: {{ id: "ses_worker_under_leg", parentID: "ses_leg" }},
}}
const ctx = {{
  location: {{ directory: {json.dumps(worktree)} }},
  session: {{ get: ({{ sessionID }}) => Effect.succeed(sessions[sessionID]) }},
}}
for (const sid of ["ses_leg", "ses_leg_helper"]) {{
  const s = await Effect.runPromise(mod.relayScope(ctx, sid, {{ ocSh: {json.dumps(str(oc_sh))} }}))
  assert.equal(s.status, "inside", sid)
  assert.equal(s.legID, "ses_leg", sid)
}}
for (const sid of ["ses_audit", "ses_worker", "ses_cond"]) {{
  const s = await Effect.runPromise(mod.relayScope(ctx, sid, {{ ocSh: {json.dumps(str(oc_sh))} }}))
  assert.equal(s.status, "outside", sid)
}}
console.log("relay-leg-by-role-only-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "relay-leg-by-role-only-ok" in proc.stdout


def test_relay_leg_guard_kill_checks_proc_opencode_session_id_pid_and_pgid_fails_closed(tmp_path: Path) -> None:
    """U3H-T1: live /proc/<pid> and /proc/<pgid>/stat + environ checks allow own PID/-pgid and fail closed otherwise."""
    worktree = str((tmp_path / "wt").resolve())
    (tmp_path / "wt").mkdir()
    _db, oc_sh, _log = _build_temp_room_db(
        tmp_path,
        sessions=[
            ("ses_own_leg", "relay-leg", "[ap:LEG010]"),
            ("ses_other_leg", "relay-leg", "[ap:LEG020]"),
        ],
        relay_series=[("[ap:SER010]", worktree, None)],
        relay_legs=[("[ap:SER010]", 1, "[ap:LEG010]", "ses_own_leg")],
    )
    view = _stage_bound_view(tmp_path)

    # Spawn three real short-lived processes in their own process groups (start_new_session=True)
    # so we verify REAL Linux /proc/<id>, /proc/<id>/stat, and /proc/<id>/environ reads.
    base_env = {k: v for k, v in os.environ.items() if k != "OPENCODE_SESSION_ID"}
    own_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env={**base_env, "OPENCODE_SESSION_ID": "ses_own_helper"},
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    other_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env={**base_env, "OPENCODE_SESSION_ID": "ses_other_leg"},
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    clean_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env=base_env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        script = _EFFECT_NODE_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "relay-leg-guard.ts"))})
const hooks = {{}}
const sessions = {{
  ses_own_leg: {{ id: "ses_own_leg" }},
  ses_own_helper: {{ id: "ses_own_helper", parentID: "ses_own_leg" }},
  ses_other_leg: {{ id: "ses_other_leg" }},
}}
const ctx = {{
  location: {{ directory: {json.dumps(worktree)} }},
  session: {{ get: ({{ sessionID }}) => Effect.succeed(sessions[sessionID]) }},
  tool: {{ hook: (name, cb) => {{ hooks[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctx, {{ ocSh: {json.dumps(str(oc_sh))} }}))

const runCmd = async (cmd) => {{
  try {{
    await Effect.runPromise(hooks["execute.before"]({{
      tool: "shell", sessionID: "ses_own_leg", id: "call_k", messageID: "m1", input: {{ command: cmd }},
    }}))
    return {{ ok: true }}
  }} catch (err) {{
    assert.ok(err instanceof Tool.Error, `expected Tool.Error for ${{cmd}}, got ${{err}}`)
    return {{ ok: false, message: err.message }}
  }}
}}

// Real Linux /proc: own helper PID and -PGID (leader pgrp === pgid) are ALLOWED.
assert.equal((await runCmd("kill -TERM {own_proc.pid}")).ok, true)
assert.equal((await runCmd("kill -TERM -{own_proc.pid}")).ok, true)
assert.equal((await runCmd("kill -- -{own_proc.pid}")).ok, true)
assert.equal((await runCmd("kill -0 {other_proc.pid}")).ok, true)
assert.equal((await runCmd("kill -l")).ok, true)
assert.equal((await runCmd("kill -TERM 0")).ok, true)

// Real Linux /proc: broadcast -1, other relay leg PID/-PGID, and sanitized child (no OPENCODE_SESSION_ID) are REFUSED.
for (const cmd of [
  "kill -9 -1",
  "kill -- -1",
  "kill -TERM {other_proc.pid}",
  "kill -TERM -{other_proc.pid}",
  "kill -9 {clean_proc.pid}",
  "kill -9 -{clean_proc.pid}",
]) {{
  const res = await runCmd(cmd)
  assert.equal(res.ok, false, `expected refusal for ${{cmd}}`)
}}

// Injected proc seam: pgrp !== pgid (non-leader PGID), UID mismatch, duplicate env, ENOENT all fail closed.
const hooks2 = {{}}
const ctx2 = {{
  location: {{ directory: {json.dumps(worktree)} }},
  session: {{ get: ({{ sessionID }}) => Effect.succeed(sessions[sessionID]) }},
  tool: {{ hook: (name, cb) => {{ hooks2[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctx2, {{
  ocSh: {json.dumps(str(oc_sh))},
  proc: {{
    getuid: () => 1000,
    lstat: (p) => {{
      if (p === "/proc/7001") return {{ uid: 2000 }}
      if (p === "/proc/7002" || p === "/proc/7003") return {{ uid: 1000 }}
      const err = new Error("ENOENT"); err.code = "ENOENT"; throw err
    }},
    readFile: (p) => {{
      if (p === "/proc/7002/stat") return "7002 (child) S 1 9999 1 0 -1"
      if (p === "/proc/7002/environ") return Buffer.from("OPENCODE_SESSION_ID=ses_own_leg\\0")
      if (p === "/proc/7003/environ") return Buffer.from("OPENCODE_SESSION_ID=ses_own_leg\\0OPENCODE_SESSION_ID=ses_own_leg\\0")
      const err = new Error("ENOENT"); err.code = "ENOENT"; throw err
    }},
  }},
}}))
for (const cmd of ["kill 7001", "kill -9 -7002", "kill 7003", "kill -TERM -7004"]) {{
  let refused = false
  try {{
    await Effect.runPromise(hooks2["execute.before"]({{
      tool: "shell", sessionID: "ses_own_leg", id: "call_k2", messageID: "m1", input: {{ command: cmd }},
    }}))
  }} catch (err) {{
    assert.ok(err instanceof Tool.Error)
    refused = true
  }}
  assert.equal(refused, true, `expected refusal for ${{cmd}}`)
}}
console.log("kill-proc-check-ok")
"""
        proc = _run_node(script)
        assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
        assert "kill-proc-check-ok" in proc.stdout
    finally:
        for child in (own_proc, other_proc, clean_proc):
            try:
                child.kill()
                child.wait(timeout=5)
            except OSError:
                pass


def test_relay_leg_guard_no_shell_owners_watch_shells_or_roots_deadline() -> None:
    """relay-leg-guard.ts and companion-schema.ts carry zero ShellOwners, watchShells, ROOTS_DEADLINE_MS, loadStampRows, or cross-hook refused Map."""
    guard_src = (WORKTREE_REPO / "plugins" / "relay-leg-guard.ts").read_text(encoding="utf-8")
    schema_src = (WORKTREE_REPO / "plugins" / "companion-schema.ts").read_text(encoding="utf-8")
    for forbidden in (
        "ShellOwners",
        "watchShells",
        "ROOTS_DEADLINE_MS",
        "permission.hook(",
        "const refused = new Map",
        "execute.after",
        "loadStampRows",
        "stamp_rows",
        "session.metadata",
        "metadata.",
        "registerToolHook",
    ):
        assert forbidden not in guard_src, f"forbidden token {forbidden!r} found in plugins/relay-leg-guard.ts"
    assert "loadStampRows" not in schema_src
    assert "stamp_rows" not in schema_src


# ----------------------------------------------------------------------------
# C3: plugins/delete-guard.ts + scripts/claude_headless/delete_guard*.py
# ----------------------------------------------------------------------------


def test_delete_guard_backup_decision_admits_and_fails_closed_no_swallow(tmp_path: Path, monkeypatch) -> None:
    """delete_guard.py admits approved backup.decisions targets on code='default' and fails closed (zero swallow) on store errors."""
    from backup import catalog as backup_catalog
    from backup import decisions as backup_decisions
    from claude_headless import delete_guard as guard

    monkeypatch.setattr(guard, "TMP_ROOTS", ())
    cfg_path = tmp_path / "delete-guard.json"
    cfg_path.write_text((WORKTREE_REPO / "config" / "delete-guard.json").read_text(encoding="utf-8"), encoding="utf-8")
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    for name in ("vault-local", "vault-library", "state", "decisions"):
        (tmp_path / name).mkdir()
    raw = json.loads((WORKTREE_REPO / "config" / "backup.json").read_text(encoding="utf-8"))
    raw.update(
        home=str(home),
        local_root=str(tmp_path / "vault-local"),
        library_root=str(tmp_path / "vault-library"),
        state_dir=str(tmp_path / "state"),
        decisions_dir=str(tmp_path / "decisions"),
    )
    bcfg = tmp_path / "backup.json"
    bcfg.write_text(json.dumps(raw), encoding="utf-8")
    cat = backup_catalog.load_catalog(bcfg, decisions_dir=tmp_path / "decisions")
    target = home / ".config" / "google-chrome-for-testing-headless" / "scoped_dir123"
    (target / "Default").mkdir(parents=True)
    (target / "Default" / "Preferences").write_text("{}", encoding="utf-8")

    # 1. Unapproved non-vault delete refuses and points to oc.sh ask "role:desk".
    env = guard.Env(home=str(home), repos=guard.REPOS)
    unapproved = guard.check(f"rm -rf {target}", "/tmp", session="ses_1", backend="opencode", env=env,
                             config_path=cfg_path, decisions_dir=tmp_path / "decisions")
    assert unapproved is not None and unapproved.deny is True
    assert unapproved.record["outcome"] == "refused"
    assert 'oc.sh ask "role:desk"' in unapproved.message

    # 2. Approved Unit 8 backup.decisions record admits cleanly (and works via host.py's dict + session_id signature too).
    req = backup_decisions.DecisionRequest("delete", [str(target)], "dan", "[ap:OJIWMN]", "C3 seam test")
    rec = backup_decisions.create_decision(req, cat, tmp_path / "decisions")
    admitted = guard.check({"command": f"rm -rf {target}"}, "/tmp", session_id="cc-host-1", env=env,
                           config_path=cfg_path, decisions_dir=tmp_path / "decisions")
    assert admitted is not None and admitted.deny is False
    assert admitted.record["outcome"] == "allowed_by_decision"
    assert admitted.record["decisions"] == [rec.decision_id]

    # 3. Broken backup.decisions store NEVER swallows to ordinary refusal: explicit fail-closed DENY naming the error.
    def broken_load(*_a, **_k):
        raise RuntimeError("decisions ledger corrupted")

    monkeypatch.setattr(backup_decisions, "load_active", broken_load)
    failed = guard.check(f"rm -rf {target}", "/tmp", session="ses_1", backend="opencode", env=env,
                         config_path=cfg_path, decisions_dir=tmp_path / "decisions")
    assert failed is not None and failed.deny is True
    assert failed.record["outcome"] == "guard_decision_error"
    assert "RuntimeError" in failed.message and "decisions ledger corrupted" in failed.message

    # 4. Unreadable config/delete-guard.json fails closed to DENY (never falls back to off).
    bad_cfg = guard.check(f"rm -rf {target}", "/tmp", session="ses_1", backend="opencode", env=env,
                          config_path=tmp_path / "missing-delete-guard.json", decisions_dir=tmp_path / "decisions")
    assert bad_cfg is not None and bad_cfg.deny is True
    assert bad_cfg.record["outcome"] == "guard_config_error"


def test_delete_guard_no_bridge_deadline_mode_json_or_state_dir_or_review_spawn(tmp_path: Path) -> None:
    """delete-guard.ts and delete_guard*.py drop deadlines, mode.json, state_dir, review spawn, and cross-hook maps; plugin rejects directly via Tool.Error."""
    ts_src = (WORKTREE_REPO / "plugins" / "delete-guard.ts").read_text(encoding="utf-8")
    py_src = (WORKTREE_REPO / "scripts" / "claude_headless" / "delete_guard.py").read_text(encoding="utf-8")
    sh_src = (WORKTREE_REPO / "scripts" / "claude_headless" / "delete_guard_shell.py").read_text(encoding="utf-8")

    for forbidden in (
        "BRIDGE_DEADLINE_MS",
        "DELETE_GUARD_STATE_DIR",
        "mode.json",
        "permission.hook(",
        "const refused = new Map",
        "execute.after",
        "session.metadata",
        "metadata.",
        "registerToolHook",
    ):
        assert forbidden not in ts_src, f"forbidden token {forbidden!r} in plugins/delete-guard.ts"

    for forbidden in (
        "DELETE_GUARD_STATE_DIR",
        "mode.json",
        "set_mode",
        "spawn_review",
        "delete_guard_review",
        "review_path",
        "recent_reviews",
        "delete_guard wait",
        "except Exception",
    ):
        assert forbidden not in py_src, f"forbidden token {forbidden!r} in delete_guard.py"

    assert "except Exception" not in sh_src

    # Prove plugins/delete-guard.ts rejects directly in Effect-native execute.before on direct & nested calls
    # through plugins/index.ts's real runScopedJSON calling real claude_headless.delete_guard.check
    # (scripts/oc_delete_guard.py itself is Unit 8 8h's pending seam on this base).
    view = _stage_bound_view(tmp_path)
    bridge_script = tmp_path / "test_delete_bridge.py"
    bridge_script.write_text(
        "import json, sys\n"
        f"sys.path.insert(0, {json.dumps(str(SCRIPTS_DIR))})\n"
        "from claude_headless import delete_guard as guard\n"
        "req = json.loads(sys.stdin.read() or '{}')\n"
        "dec = guard.check(req.get('command'), req.get('cwd'), session=req.get('session'),\n"
        "                  backend=req.get('backend') or 'opencode')\n"
        "print(json.dumps({'deny': bool(dec and dec.deny), 'message': dec.message if dec else None,\n"
        "                  'outcome': dec.record.get('outcome') if dec else 'pass'}))\n",
        encoding="utf-8",
    )
    script = _EFFECT_NODE_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "delete-guard.ts"))})
assert.equal(mod.default.id, "opencode-companion.delete-guard")
assert.equal(typeof mod.default.effect, "function")
assert.equal(mod.default.setup, undefined)

const hooks = {{}}
const ctx = {{
  location: {{ directory: "/work/tree" }},
  session: {{
    get: ({{ sessionID }}) => Effect.succeed(
      sessionID === "ses_leaf" ? {{ id: "ses_leaf", parentID: "ses_root", location: {{ directory: "/work/tree" }} }} : {{ id: "ses_root" }}
    ),
  }},
  tool: {{ hook: (name, cb) => {{ hooks[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctx, {{ scriptPath: {json.dumps(str(bridge_script))} }}))
assert.deepEqual(Object.keys(hooks), ["execute.before"])

// Direct and nested execute.before calls against real delete_guard.check reject directly with Tool.Error (policy refusal).
for (const callId of ["call_direct", "call_nested"]) {{
  let caught
  try {{
    await Effect.runPromise(hooks["execute.before"]({{
      tool: "shell", sessionID: "ses_leaf", id: callId, messageID: "m1", input: {{ command: 'rm -rf "$HOME"' }},
    }}))
  }} catch (e) {{ caught = e }}
  assert.ok(caught instanceof Tool.Error, `expected Tool.Error for ${{callId}}`)
  assert.match(caught.message, /your home folder/)
  assert.match(caught.message, /oc\\.sh ask "role:desk"/)
}}

// Bridge failure (broken script) fails closed with Tool.Error naming BRIDGE_FAILED.
const hooksFail = {{}}
const ctxFail = {{
  ...ctx,
  tool: {{ hook: (name, cb) => {{ hooksFail[name] = cb; return Effect.succeed({{ dispose: Effect.void }}) }} }},
}}
await Effect.runPromise(mod.default.effect(ctxFail, {{ scriptPath: {json.dumps(str(tmp_path / "missing_bridge.py"))} }}))
let caughtFail
try {{
  await Effect.runPromise(hooksFail["execute.before"]({{
    tool: "shell", sessionID: "ses_leaf", id: "call_fail", messageID: "m1", input: {{ command: 'rm -rf "$HOME"' }},
  }}))
}} catch (e) {{ caughtFail = e }}
assert.ok(caughtFail instanceof Tool.Error)
assert.match(caughtFail.message, /bridge failed/)
console.log("delete-guard-effect-bridge-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "delete-guard-effect-bridge-ok" in proc.stdout




# --------------------------------------------------------------------------- C4: runon-safeguard.ts

_EFFECT_HOOKS_PRELUDE = """
import assert from "node:assert/strict"
import { registerHooks } from "node:module"

const effectSource = `
export class FiberInterrupted extends Error {
  constructor() { super("interrupted"); this.name = "FiberInterrupted" }
}
function make(run) {
  return {
    _eff: true,
    run,
    pipe(...fns) { return fns.reduce((acc, fn) => fn(acc), this) },
    *[Symbol.iterator]() { return yield this },
  }
}
export const Effect = {
  void: make(() => Promise.resolve(undefined)),
  sync: (fn) => make(() => Promise.resolve().then(fn)),
  succeed: (v) => make(() => Promise.resolve(v)),
  fail: (e) => make(() => Promise.reject(e)),
  promise: (fn) => make(() => Promise.resolve().then(fn)),
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) => new Promise((resolve, reject) => {
    if (rt.signal?.aborted && !rt.uninterruptible) { reject(new FiberInterrupted()); return }
    const onAbort = () => { if (!rt.uninterruptible) reject(new FiberInterrupted()) }
    rt.signal?.addEventListener("abort", onAbort, { once: true })
    Promise.resolve().then(() => fn(rt.signal)).then(
      (val) => { rt.signal?.removeEventListener("abort", onAbort); resolve(val) },
      (err) => {
        rt.signal?.removeEventListener("abort", onAbort)
        if (err instanceof FiberInterrupted || (rt.signal?.aborted && !rt.uninterruptible)) {
          reject(new FiberInterrupted())
          return
        }
        reject(onErr ? onErr(err) : err)
      },
    )
  })),
  catch: (onError) => (eff) => make(async (rt) => {
    try {
      return await eff.run(rt)
    } catch (err) {
      if (err instanceof FiberInterrupted || (rt.signal?.aborted && !rt.uninterruptible)) throw err
      const recovery = onError(err)
      return recovery && recovery._eff ? await recovery.run(rt) : recovery
    }
  }),
  uninterruptible: (eff) => make((rt) => eff.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })),
  callback: (register) => make((rt) => new Promise((resolve, reject) => {
    let done = false
    const finish = (eff) => {
      if (done) return
      done = true
      rt.signal?.removeEventListener("abort", onAbort)
      eff.run(rt).then(resolve, reject)
    }
    const onAbort = () => {
      if (done) return
      done = true
      reject(new FiberInterrupted())
    }
    if (rt.signal?.aborted) { onAbort(); return }
    rt.signal?.addEventListener("abort", onAbort, { once: true })
    register(finish)
  })),
  acquireRelease: (acquire, release) => make(async (rt) => {
    const resource = await acquire.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })
    rt.finalizers.push(() => release(resource).run({ ...rt, signal: new AbortController().signal, finalizers: [], uninterruptible: true }))
    return resource
  }),
  scoped: (eff) => make(async (rt) => {
    const finalizers = []
    try {
      return await eff.run({ ...rt, finalizers })
    } finally {
      for (let i = finalizers.length - 1; i >= 0; i--) {
        await finalizers[i]()
      }
    }
  }),
  gen: (fn) => make(async (rt) => {
    const gen = fn()
    let step = gen.next()
    while (!step.done) {
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      const yielded = step.value
      if (!yielded || !yielded._eff) throw new TypeError("Effect.gen yielded a non-Effect value")
      const val = await yielded.run(rt)
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      step = gen.next(val)
    }
    return step.value
  }),
  runPromise: (eff, opts = {}) => eff.run({ signal: opts.signal ?? new AbortController().signal, finalizers: [] }),
}
`

const pluginEffectSource = `
export const Tool = {
  Error: class ToolError extends Error {
    constructor({ message, error } = {}) {
      super(message)
      this._tag = "Tool.Error"
      this.name = "Tool.Error"
      this.error = error
    }
  },
}
`

const adapterSource = `
import { Effect } from "effect"
export function fromPromise(plugin) {
  return {
    id: plugin.id,
    effect: (ctx) => Effect.acquireRelease(
      Effect.promise(() => Promise.resolve(plugin.setup(ctx))),
      (cleanup) => typeof cleanup === "function" ? Effect.promise(() => Promise.resolve(cleanup())) : Effect.void,
    ),
  }
}
`

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "effect") return { shortCircuit: true, url: "virtual:effect" }
    if (specifier === "@opencode/plugin/effect") return { shortCircuit: true, url: "virtual:plugin-effect" }
    if (specifier === "@opencode/plugin/promise/adapter") return { shortCircuit: true, url: "virtual:plugin-adapter" }
    return nextResolve(specifier, context)
  },
  load(url, context, nextLoad) {
    if (url === "virtual:effect") return { shortCircuit: true, format: "module", source: effectSource }
    if (url === "virtual:plugin-effect") return { shortCircuit: true, format: "module", source: pluginEffectSource }
    if (url === "virtual:plugin-adapter") return { shortCircuit: true, format: "module", source: adapterSource }
    return nextLoad(url, context)
  },
})

const { Effect } = await import("effect")
"""


def test_runon_no_local_subprocess_child_kill_deadlines(tmp_path: Path) -> None:
    """runon-safeguard.ts has zero local child.kill() deadlines and kills detector -pgid via runScopedJSON on interrupt."""
    source = (WORKTREE_REPO / "plugins" / "runon-safeguard.ts").read_text(encoding="utf-8")
    for forbidden in ("setTimeout", "child.kill", "processJSON", "CLEANUP_DEADLINE_MS", "homedir", ".local/share/opencode-companion"):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in plugins/runon-safeguard.ts"
    assert "runScopedJSON" in source
    assert "config/runon-vocabulary.json" in source

    # Stage a tmp bound view with a real sleeping detector stub that spawns a grandchild,
    # proving the default bridge() -> plugins/index.ts runScopedJSON kills -pgid on fiber interrupt.
    view = _stage_bound_view(tmp_path, write_manifest=True)
    (view / "scripts").unlink()
    (view / "scripts").mkdir()
    pids_file = tmp_path / "detector-pids.json"
    (view / "scripts" / "runon_detector.py").write_text(
        f"""import json, os, subprocess, sys, time
from pathlib import Path
grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
Path({json.dumps(str(pids_file))}).write_text(json.dumps({{"pid": os.getpid(), "grandchild": grandchild.pid}}), encoding="utf-8")
time.sleep(300)
""",
        encoding="utf-8",
    )
    script = _EFFECT_HOOKS_PRELUDE + f"""
import {{ readFileSync }} from "node:fs"
const mod = await import({json.dumps(str(view / "plugins" / "runon-safeguard.ts"))})
assert.equal(mod.vocabularyPath(), {json.dumps(str((view / "config" / "runon-vocabulary.json").resolve()))})

let beforeHook
const ctx = {{
  tool: {{ hook: (name, cb) => Effect.sync(() => {{ if (name === "execute.before") beforeHook = cb }}) }},
  session: {{ context: () => Effect.succeed([]) }},
}}
await Effect.runPromise(mod.default.effect(ctx))

const controller = new AbortController()
const running = Effect.runPromise(
  beforeHook({{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ node_handle: "x", text: "hello" }} }}, sessionID: "ses_1", messageID: "msg_1", id: "call_1", agent: "a" }}),
  {{ signal: controller.signal }},
)

const pidsPath = {json.dumps(str(pids_file))}
const waitUntil = Date.now() + 5000
let pids = null
while (Date.now() < waitUntil) {{
  try {{
    const raw = readFileSync(pidsPath, "utf8")
    if (raw.endsWith("}}")) {{ pids = JSON.parse(raw); break }}
  }} catch {{}}
  await new Promise((r) => setTimeout(r, 25))
}}
assert.ok(pids && pids.pid > 0 && pids.grandchild > 0, "detector and grandchild must start")
controller.abort()
await assert.rejects(() => running, /interrupted/)

for (const [label, pid] of [["detector", pids.pid], ["grandchild", pids.grandchild]]) {{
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
  assert.equal(alive, false, `${{label}} (${{pid}}) must be SIGKILLed and reaped via runScopedJSON`)
}}
console.log("runon-pgid-cleanup-ok")
"""
    proc = _run_node(script, timeout=25)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "runon-pgid-cleanup-ok" in proc.stdout


def test_runon_model_from_message_id_or_not_known(tmp_path: Path) -> None:
    """runon-safeguard.ts reads model once from ctx.session.context by event.messageID, else 'not known'."""
    view = _stage_bound_view(tmp_path, write_manifest=True)
    script = _EFFECT_HOOKS_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "runon-safeguard.ts"))})

// 1. Exact assistant message match returns that message's model with zero model.request hook.
let sessionHookCalls = 0
let beforeHook
const alerts = []
const warns = []
const ctx = {{
  session: {{
    hook: () => {{ sessionHookCalls++; return Effect.void }},
    context: () => Effect.succeed([
      {{ id: "msg_prev", model: {{ providerID: "openai", id: "wrong-old" }} }},
      {{ id: "msg_cur", model: {{ providerID: "openai", id: "gpt-6.1-sol-fast" }} }},
    ]),
  }},
  tool: {{ hook: (_n, cb) => Effect.sync(() => {{ beforeHook = cb }}) }},
}}
await Effect.runPromise(mod.setupSafeguard(ctx, {{
  cleanup: false,
  bridge: () => Effect.succeed({{ results: [{{ triggered: true, glue: true, excerpt: "gluedtext" }}] }}),
  alert: (p) => Effect.sync(() => {{ alerts.push(p) }}),
  warn: (m) => warns.push(m),
}}))
assert.equal(sessionHookCalls, 0)
await Effect.runPromise(beforeHook({{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "gluedtext" }} }}, sessionID: "ses_1", messageID: "msg_cur", id: "call_1", agent: "a" }}))
assert.deepEqual(alerts[0].model, {{ providerID: "openai", id: "gpt-6.1-sol-fast" }})

// 2. Missing messageID -> "not known" (no fallback).
await Effect.runPromise(beforeHook({{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "gluedtext" }} }}, sessionID: "ses_1", messageID: "msg_missing", id: "call_2", agent: "a" }}))
assert.equal(alerts[1].model, "not known")

// 3. Unreadable ctx.session.context -> visible warning + "not known".
let failBefore
const failAlerts = []
const failWarns = []
await Effect.runPromise(mod.setupSafeguard({{
  session: {{ context: () => Effect.fail(new Error("db read error")) }},
  tool: {{ hook: (_n, cb) => Effect.sync(() => {{ failBefore = cb }}) }},
}}, {{
  cleanup: false,
  bridge: () => Effect.succeed({{ results: [{{ triggered: true, glue: true, excerpt: "gluedtext" }}] }}),
  alert: (p) => Effect.sync(() => {{ failAlerts.push(p) }}),
  warn: (m) => failWarns.push(m),
}}))
await Effect.runPromise(failBefore({{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "gluedtext" }} }}, sessionID: "ses_1", messageID: "msg_cur", id: "call_3", agent: "a" }}))
assert.equal(failAlerts[0].model, "not known")
assert.ok(failWarns.some((w) => w.includes("db read error")))
console.log("runon-model-lookup-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "runon-model-lookup-ok" in proc.stdout


def test_runon_repair_bound_means_only_repair_failed(tmp_path: Path) -> None:
    """REPAIR_BOUND_MS aborts only that repair, logs visibly, records repair: failed, and lets write proceed; fiber interrupt propagates."""
    view = _stage_bound_view(tmp_path, write_manifest=True)
    script = _EFFECT_HOOKS_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "runon-safeguard.ts"))})
assert.equal(mod.REPAIR_BOUND_MS, 900_000)

// 1. Timeout bound aborts repair, records repair: failed (<err>), logs visibly, and leaves input intact.
let seenSignal
let beforeHook
const alerts = []
const warns = []
await Effect.runPromise(mod.setupSafeguard({{
  session: {{ context: () => Effect.succeed([{{ id: "msg_1", model: "openai/gpt-6.1-sol" }}]) }},
  tool: {{ hook: (_n, cb) => Effect.sync(() => {{ beforeHook = cb }}) }},
}}, {{
  cleanup: true,
  repairBoundMs: 25,
  bridge: () => Effect.succeed({{ results: [{{ triggered: true, glue: true, excerpt: "badglue" }}] }}),
  generate: (_prompt, signal) => {{
    seenSignal = signal
    return new Promise((_resolve, reject) => {{
      const keepAlive = setTimeout(() => {{}}, 5_000)
      signal.addEventListener("abort", () => {{ clearTimeout(keepAlive); reject(signal.reason) }}, {{ once: true }})
    }})
  }},
  alert: (p) => Effect.sync(() => {{ alerts.push(p) }}),
  warn: (m) => warns.push(m),
}}))
const rawInput = {{ verb: "append_note", params: {{ text: "badglue" }} }}
const ev = {{ tool: "workflowy_node", input: rawInput, sessionID: "ses_1", messageID: "msg_1", id: "call_1", agent: "a" }}
await Effect.runPromise(beforeHook(ev))
assert.equal(seenSignal.aborted, true)
assert.equal(ev.input, rawInput, "timed-out repair must leave original write untouched")
assert.equal(alerts.length, 1)
assert.match(alerts[0].hits[0].repair, /^failed \\(/)
assert.ok(warns.length >= 1)

// 2. Fiber interrupt aborts immediately via AbortSignal.any and propagates interruption without alert.
let intSignal
let intBefore
const intAlerts = []
await Effect.runPromise(mod.setupSafeguard({{
  session: {{ context: () => Effect.succeed([]) }},
  tool: {{ hook: (_n, cb) => Effect.sync(() => {{ intBefore = cb }}) }},
}}, {{
  cleanup: true,
  repairBoundMs: 60_000,
  bridge: () => Effect.succeed({{ results: [{{ triggered: true, glue: true, excerpt: "badglue" }}] }}),
  generate: (_prompt, signal) => {{ intSignal = signal; return new Promise(() => {{}}) }},
  alert: (p) => Effect.sync(() => {{ intAlerts.push(p) }}),
  warn: () => {{}},
}}))
const controller = new AbortController()
const p = Effect.runPromise(intBefore({{ tool: "workflowy_node", input: rawInput, sessionID: "ses_1", messageID: "msg_1", id: "call_2", agent: "a" }}), {{ signal: controller.signal }})
await new Promise((r) => setImmediate(r))
controller.abort()
await assert.rejects(() => p, /interrupted/)
assert.equal(intSignal.aborted, true)
assert.equal(intAlerts.length, 0)
console.log("runon-repair-bound-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "runon-repair-bound-ok" in proc.stdout


def test_runon_capture_in_before_once_repair_returns_short_joins_silent(tmp_path: Path) -> None:
    """Capture runs awaited in execute.before after repair returns, honoring short_joins_only(payload)."""
    import oc_runon_alert  # noqa: E402

    view = _stage_bound_view(tmp_path, write_manifest=True)
    script = _EFFECT_HOOKS_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "runon-safeguard.ts"))})

const trace = []
const payloads = []
let beforeHook
await Effect.runPromise(mod.setupSafeguard({{
  session: {{ context: () => Effect.succeed([{{ id: "msg_1", model: {{ providerID: "openai", id: "gpt-6.1-sol" }} }}]) }},
  tool: {{ hook: (_n, cb) => Effect.sync(() => {{ beforeHook = cb }}) }},
}}, {{
  cleanup: true,
  bridge: (req) => Effect.succeed("full" in req
    ? {{ results: req.full.map(([_a, b]) => ({{ valid: true, text: b }})) }}
    : {{ results: req.texts.map((t) => ({{ triggered: true, glue: t.includes("GLUE"), excerpt: t }})) }}),
  generate: async (prompt) => {{
    trace.push("repair")
    const field = JSON.parse(prompt).field
    return {{ text: field.replace("GLUE", "GL UE").replace("SHORT", "SH ORT") }}
  }},
  alert: (payload) => Effect.tryPromise({{
    try: async () => {{
      trace.push("alert:start")
      await new Promise((r) => setTimeout(r, 15))
      payloads.push(payload)
      trace.push("alert:done")
    }},
    catch: (e) => e,
  }}),
  warn: () => {{}},
}}))

// Short joins only (glue === false)
await Effect.runPromise(beforeHook({{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "SHORT" }} }}, sessionID: "ses_1", messageID: "msg_1", id: "call_short", agent: "a" }}))
assert.deepEqual(trace, ["repair", "alert:start", "alert:done"], "alert must run awaited in execute.before after repair returns")
assert.equal(payloads[0].short_joins_only, true)
assert.equal(payloads[0].hits[0].repair, "repaired")

// Glued hit (glue === true)
await Effect.runPromise(beforeHook({{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "GLUE" }} }}, sessionID: "ses_1", messageID: "msg_1", id: "call_glue", agent: "a" }}))
assert.equal(payloads[1].short_joins_only, false)
assert.equal(payloads[1].hits[0].repair, "repaired")
console.log(JSON.stringify(payloads))
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    payloads = json.loads(proc.stdout.strip())
    assert oc_runon_alert.short_joins_only(payloads[0]) is True
    assert oc_runon_alert.short_joins_only(payloads[1]) is False


def test_runon_no_capture_once_claim_window_a(tmp_path: Path) -> None:
    """Honest Window A scope: re-running the same call id runs detect, repair, and capture again with no cache."""
    view = _stage_bound_view(tmp_path, write_manifest=True)
    script = _EFFECT_HOOKS_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "runon-safeguard.ts"))})
let beforeHook
let repairCalls = 0
const alerts = []
await Effect.runPromise(mod.setupSafeguard({{
  session: {{ context: () => Effect.succeed([]) }},
  tool: {{ hook: (_n, cb) => Effect.sync(() => {{ beforeHook = cb }}) }},
}}, {{
  cleanup: true,
  bridge: (req) => Effect.succeed("full" in req
    ? {{ results: req.full.map(([_a, b]) => ({{ valid: true, text: b }})) }}
    : {{ results: req.texts.map((t) => ({{ triggered: true, glue: true, excerpt: t }})) }}),
  generate: async () => {{ repairCalls++; return {{ text: "repaired text" }} }},
  alert: (p) => Effect.sync(() => {{ alerts.push(p) }}),
  warn: () => {{}},
}}))

const sharedKey = {{ protocol: 1, invocation_id: "nxi1-11111111-2222-4333-8444-555555555555", intent: "invoke" }}
const ev1 = {{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "repairedtext", _nexus: sharedKey }} }}, sessionID: "ses_1", messageID: "msg_1", id: "call_same", agent: "a" }}
const ev2 = {{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "repairedtext", _nexus: sharedKey }} }}, sessionID: "ses_1", messageID: "msg_1", id: "call_same", agent: "a" }}
await Effect.runPromise(beforeHook(ev1))
await Effect.runPromise(beforeHook(ev2))
assert.equal(repairCalls, 2)
assert.equal(alerts.length, 2)
assert.equal(alerts[0].call, "call_same")
assert.equal(alerts[1].call, "call_same")
console.log("runon-window-a-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "runon-window-a-ok" in proc.stdout


def test_runon_repair_through_proxy_with_hook_session(tmp_path: Path) -> None:
    """Repair routes through oc-payload-proxy OpenAI route from config/transport_routes.json carrying hooked event.sessionID."""
    view = _stage_bound_view(tmp_path, write_manifest=True)
    script = _EFFECT_HOOKS_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "runon-safeguard.ts"))})
let beforeHook
const requests = []
const sse = 'event: response.completed\\ndata: ' + JSON.stringify({{
  type: "response.completed",
  response: {{ status: "completed", usage: {{ total_tokens: 12 }}, output: [{{ type: "message", content: [{{ type: "output_text", text: "repaired text" }}] }}] }},
}}) + '\\n\\n'
await Effect.runPromise(mod.setupSafeguard({{
  session: {{ context: () => Effect.succeed([{{ id: "msg_1", model: {{ providerID: "openai", id: "gpt-6.1-sol" }} }}]) }},
  tool: {{ hook: (_n, cb) => Effect.sync(() => {{ beforeHook = cb }}) }},
  integration: {{
    connection: {{
      active: (provider) => Effect.sync(() => ({{ provider, id: "conn_1" }})),
      resolve: () => Effect.succeed({{ type: "oauth", access: "tok_test" }}),
    }},
  }},
}}, {{
  cleanup: true,
  bridge: (req) => Effect.succeed("full" in req
    ? {{ results: req.full.map(([_a, b]) => ({{ valid: true, text: b }})) }}
    : {{ results: req.texts.map((t) => ({{ triggered: true, glue: true, excerpt: t }})) }}),
  send: async (url, init) => {{
    requests.push({{ url, headers: init.headers, body: JSON.parse(init.body) }})
    return new Response(sse, {{ status: 200 }})
  }},
  alert: () => Effect.void,
  warn: () => {{}},
}}))
const ev = {{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "repairedtext" }} }}, sessionID: "ses_hooked_abc", messageID: "msg_1", id: "call_1", agent: "a" }}
await Effect.runPromise(beforeHook(ev))
assert.equal(requests.length, 1)
assert.equal(requests[0].url, "http://127.0.0.1:4097/openai/v1/responses")
assert.equal(requests[0].headers["session-id"], "ses_hooked_abc")
assert.equal(requests[0].headers["x-opencode-session-id"], "ses_hooked_abc")
assert.equal(requests[0].body.model, "gpt-6.1-sol")
assert.equal(ev.input.params.text, "repaired text")
console.log("runon-proxy-session-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "runon-proxy-session-ok" in proc.stdout


def test_runon_no_global_cache_invocation_owner_or_detached_alert(tmp_path: Path) -> None:
    """runon-safeguard.ts has zero globalThis caches, INVOCATION_OWNER, execute.after, model.request, or detached alerts."""
    source = (WORKTREE_REPO / "plugins" / "runon-safeguard.ts").read_text(encoding="utf-8")
    for forbidden in (
        "globalThis",
        "INVOCATION_OWNER",
        "DECISIONS",
        "forwardInput",
        "execute.after",
        "model.request",
        "https://api.openai.com",
        "runon-cleanup-",
        "void Promise.resolve().then",
        "isEffectLike",
        "toEffect",
        "_eff",
    ):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in plugins/runon-safeguard.ts"

    view = _stage_bound_view(tmp_path, write_manifest=True)
    script = _EFFECT_HOOKS_PRELUDE + f"""
const mod = await import({json.dumps(str(view / "plugins" / "runon-safeguard.ts"))})
const toolHooks = []
const sessionHooks = []
let alertFinished = false
let beforeHook
await Effect.runPromise(mod.setupSafeguard({{
  session: {{
    hook: (n) => {{ sessionHooks.push(n); return Effect.void }},
    context: () => Effect.succeed([]),
  }},
  tool: {{
    hook: (n, cb) => Effect.sync(() => {{ toolHooks.push(n); if (n === "execute.before") beforeHook = cb }}),
  }},
}}, {{
  cleanup: false,
  bridge: () => Effect.succeed({{ results: [{{ triggered: true, glue: true, excerpt: "glue" }}] }}),
  alert: () => Effect.tryPromise({{
    try: async () => {{
      await new Promise((r) => setTimeout(r, 20))
      alertFinished = true
    }},
    catch: (e) => e,
  }}),
  warn: () => {{}},
}}))
assert.deepEqual(toolHooks, ["execute.before"])
assert.deepEqual(sessionHooks, [])
const symbolsBefore = Object.getOwnPropertySymbols(globalThis)
await Effect.runPromise(beforeHook({{ tool: "workflowy_node", input: {{ verb: "append_note", params: {{ text: "glue" }} }}, sessionID: "ses_1", messageID: "msg_1", id: "call_1", agent: "a" }}))
assert.equal(alertFinished, true, "alert must complete before execute.before resolves (never detached)")
assert.deepEqual(Object.getOwnPropertySymbols(globalThis), symbolsBefore, "must not attach any Symbol to globalThis")
console.log("runon-no-global-cache-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "runon-no-global-cache-ok" in proc.stdout


# --------------------------------------------------------------------------- C5: mcp-fetch-timeout.ts

def test_mcp_fetch_timeout_no_fetch_wrapper_native_bounds_checked(tmp_path: Path) -> None:
    """mcp-fetch-timeout.ts drops fetch wrapper/text-match/caches, uses deterministic SHA-256 keys and typed-only retry, and checks native 1 h MCP bounds."""
    source = (WORKTREE_REPO / "plugins" / "mcp-fetch-timeout.ts").read_text(encoding="utf-8")
    for forbidden in (
        "STATE_KEY",
        "globalThis",
        "workflowyFetch",
        "getCapturedFetchSource",
        "NOT_SENT_MESSAGE",
        "unknownReply",
        "execute.after",
        "mcp.transform",
        "isNotSentError",
    ):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in plugins/mcp-fetch-timeout.ts"
    assert "Desk D-485" in source

    # Native OpenCode MCP execution and catalog bounds stay at 3,600,000 ms (1 hour).
    oc_cfg = json.loads((WORKTREE_REPO / "config" / "opencode.json").read_text(encoding="utf-8"))
    assert oc_cfg["mcp"]["timeout"]["execution"] == 3_600_000
    assert oc_cfg["mcp"]["timeout"]["catalog"] == 3_600_000

    view = _stage_bound_view(tmp_path, write_manifest=True)
    script = f"""
import assert from "node:assert/strict"
const mod = await import({json.dumps(str(view / "plugins" / "mcp-fetch-timeout.ts"))})
const {{ default: Plugin, invocationKey, refusedConnection, NOT_SENT_DELAYS_S }} = mod

// 1. Deterministic SHA-256 key, UUID v4 bits, same on re-run, new on new call id.
const k1 = invocationKey("ses_x", "msg_1", "call_1")
const k2 = invocationKey("ses_x", "msg_1", "call_1")
const k3 = invocationKey("ses_x", "msg_1", "call_2")
assert.match(k1, /^nxi1-[0-9a-f]{{8}}-[0-9a-f]{{4}}-4[0-9a-f]{{3}}-[89ab][0-9a-f]{{3}}-[0-9a-f]{{12}}$/)
assert.equal(k1, k2)
assert.notEqual(k1, k3)

// 2. Missing ctx.tool.transform refuses plugin load by name.
await assert.rejects(() => Plugin.setup({{ tool: {{ hook: async () => {{}} }} }}), /ctx\\.tool\\.transform is required/)

// 3. Typed-only refusedConnection; text-only ECONNREFUSED message is NOT retried.
const textOnly = Object.assign(new Error('MCP tool "node" on server "workflowy" failed: ECONNREFUSED: Unable to connect. Is the computer able to access the url?'), {{ _tag: "Tool.Error" }})
assert.equal(refusedConnection(textOnly), false)
const typed = Object.assign(new Error("connect failed"), {{ code: "ECONNREFUSED" }})
assert.equal(refusedConnection(typed), true)

// 4. Full hook + transform check with zero global fetch mutation.
const fetchBefore = globalThis.fetch
let beforeHook, transformCb
await Plugin.setup({{
  tool: {{
    hook: async (_n, cb) => {{ beforeHook = cb }},
    transform: async (cb) => {{ transformCb = cb }},
  }},
}})
assert.equal(globalThis.fetch, fetchBefore, "globalThis.fetch must never be wrapped")

NOT_SENT_DELAYS_S.splice(0, Infinity, 0, 0)
let attempts = 0
const tool = {{
  id: "workflowy_node",
  execute: async (input) => {{
    attempts++
    if (attempts === 1) throw typed
    return {{ ok: true, key: input.params._nexus.invocation_id }}
  }},
}}
transformCb({{
  list: () => [tool],
  update: (_id, fn) => fn(tool),
}})
const ev = {{ tool: "workflowy_node", sessionID: "ses_x", messageID: "msg_1", id: "call_1", input: {{ verb: "append_note", params: {{ text: "ok" }} }} }}
beforeHook(ev)
const res = await tool.execute(ev.input, {{ signal: new AbortController().signal }})
assert.deepEqual(res, {{ ok: true, key: k1 }})
assert.equal(attempts, 2)

// Editor errors propagate visibly (never caught).
assert.throws(() => transformCb({{ list: () => {{ throw new Error("transform failed") }}, update: () => {{}} }}), /transform failed/)
console.log("mcp-fetch-timeout-ok")
"""
    proc = _run_node(script)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "mcp-fetch-timeout-ok" in proc.stdout


