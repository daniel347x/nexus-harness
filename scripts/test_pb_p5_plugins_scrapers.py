"""Destination 2 plugin bundle, companion-schema fail-closed, and Python config-reader acceptance tests.

Verifies the surviving Tail Packet 1 PB-P5 contracts on Destination 2:
- anthropic-cache-role.ts stamps x-oc-agent solely from event.agent on proxied Anthropic requests,
  leaves direct URLs and blank/absent agents untouched, and performs zero session.get reads.
- companion-schema.ts fails closed with CompanionSchemaError on corrupt/wrong-schema/missing JSON,
  and Effect-native plugins/index.ts registers the exact COMPANION_EXPECTED_PLUGIN_IDS bundle
  (10 active children after billing-identity.ts and retired-conductor-guard.ts cuts;
  companion-schema.ts is NOT registered as a plugin).
- config/prompt_rules.json owns readable_prose.{rule, reminder} ONLY (NO gpt_match key),
  plugins/readable-prose.ts loads rule/reminder via companion-schema.ts and GPT membership via
  config/models.json, Python readers (oc_common, oc_prose_probe, oc_provider_check,
  transport_routes) read JSON configs directly with zero scrapers, and context-status.ts,
  relay-leg-guard.ts, and command-memory-cap.ts run cleanly on bound JSON configs.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from test_published_source_fixture import write_bound_snapshot_manifest  # noqa: E402


_NODE_EFFECT_PRELUDE = """
import { registerHooks } from "node:module";

const effectSource = `
class FiberInterrupted extends Error { constructor() { super("interrupted"); this.name = "FiberInterrupted"; } }
export const Cause = {
  fail: (error) => ({ _tag: "Fail", error }),
  interrupt: () => ({ _tag: "Interrupt" }),
  hasInterruptsOnly: (cause) => cause?._tag === "Interrupt",
  squash: (cause) => cause?._tag === "Fail" ? cause.error : cause,
  pretty: (cause) => String(cause?._tag === "Fail" ? (cause.error?.message ?? cause.error) : cause),
};
export const Exit = {
  succeed: (value) => ({ _tag: "Success", value }),
  fail: (cause) => ({ _tag: "Failure", cause }),
  isSuccess: (exit) => exit?._tag === "Success",
  isFailure: (exit) => exit?._tag === "Failure",
};
function make(run) { return { _eff: true, run, pipe(...fns) { return fns.reduce((acc, fn) => fn(acc), this); }, *[Symbol.iterator]() { return yield this; } }; }
export const Effect = {
  void: make(() => Promise.resolve(undefined)),
  sync: (fn) => make(() => Promise.resolve().then(fn)),
  succeed: (v) => make(() => Promise.resolve(v)),
  fail: (e) => make(() => Promise.reject(e)),
  failCause: (cause) => make(() => Promise.reject(Cause.hasInterruptsOnly(cause) ? new FiberInterrupted() : Cause.squash(cause))),
  promise: (fn) => make(() => Promise.resolve().then(fn)),
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) => Promise.resolve().then(() => fn(rt.signal)).catch((e) => Promise.reject(onErr ? onErr(e) : e))),
  context: () => make((rt) => Promise.resolve(rt.context ?? {})),
  updateContext: (fn) => (eff) => make((rt) => eff.run({ ...rt, context: fn(rt.context ?? {}) })),
  logError: () => make(() => Promise.resolve(undefined)),
  map: (fn) => (eff) => make(async (rt) => fn(await eff.run(rt))),
  catch: (fn) => (eff) => make(async (rt) => {
    try { return await eff.run(rt); } catch (err) {
      if (err instanceof FiberInterrupted) throw err;
      return await fn(err).run(rt);
    }
  }),
  catchCause: (fn) => (eff) => make(async (rt) => {
    try { return await eff.run(rt); } catch (err) {
      const cause = err instanceof FiberInterrupted ? Cause.interrupt() : Cause.fail(err);
      return await fn(cause).run(rt);
    }
  }),
  onExit: (fn) => (eff) => make(async (rt) => {
    try {
      const val = await eff.run(rt);
      const c = fn(Exit.succeed(val));
      if (c && c._eff) await c.run({ ...rt, signal: new AbortController().signal, uninterruptible: true });
      return val;
    } catch (err) {
      const cause = err instanceof FiberInterrupted ? Cause.interrupt() : Cause.fail(err);
      const c = fn(Exit.fail(cause));
      if (c && c._eff) await c.run({ ...rt, signal: new AbortController().signal, uninterruptible: true });
      throw err;
    }
  }),
  uninterruptible: (eff) => make((rt) => eff.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })),
  callback: (register) => make((rt) => new Promise((resolve, reject) => {
    let done = false;
    const finish = (eff) => {
      if (done) return;
      done = true;
      rt.signal?.removeEventListener("abort", onAbort);
      eff.run(rt).then(resolve, reject);
    };
    const onAbort = () => {
      if (done) return;
      done = true;
      reject(new FiberInterrupted());
    };
    if (rt.signal?.aborted) { onAbort(); return; }
    rt.signal?.addEventListener("abort", onAbort, { once: true });
    register(finish);
  })),
  addFinalizer: (fn) => make(async (rt) => {
    rt.finalizers.push(() => fn().run({ ...rt, signal: new AbortController().signal, finalizers: [], uninterruptible: true }));
  }),
  forkDetach: (eff) => make(async () => {
    const controller = new AbortController();
    const promise = eff.run({ signal: controller.signal, finalizers: [] }).catch(() => undefined);
    return { async interrupt() { controller.abort(); try { await promise; } catch {} } };
  }),
  acquireRelease: (acquire, release) => make(async (rt) => {
    const resource = await acquire.run({ ...rt, signal: new AbortController().signal });
    rt.finalizers.push(() => release(resource).run({ ...rt, signal: new AbortController().signal, finalizers: [] }));
    return resource;
  }),
  scoped: (eff) => make(async (rt) => {
    const finalizers = [];
    try {
      return await eff.run({ ...rt, finalizers });
    } finally {
      for (let i = finalizers.length - 1; i >= 0; i--) {
        await finalizers[i]();
      }
    }
  }),
  gen: (fn) => make(async (rt) => {
    const gen = fn();
    let step = gen.next();
    while (!step.done) {
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted();
      const yielded = step.value;
      if (!yielded || !yielded._eff) throw new TypeError("Effect.gen yielded a non-Effect value");
      const val = await yielded.run(rt);
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted();
      step = gen.next(val);
    }
    return step.value;
  }),
  runPromise: (eff, opts = {}) => eff.run({ signal: opts.signal ?? new AbortController().signal, finalizers: [] }),
};
export const Fiber = {
  interrupt: (fiber) => make(async () => { if (fiber && fiber.interrupt) await fiber.interrupt(); }),
};
export const Stream = {
  runForEach: (fn) => (stream) => make(async (rt) => {
    const iter = stream[Symbol.asyncIterator]();
    while (!rt.signal?.aborted) {
      const next = await iter.next();
      if (next.done) break;
      const eff = fn(next.value);
      if (eff && eff._eff) await eff.run(rt);
    }
  }),
};
`;

const pluginEffectSource = `
export const Tool = {
  Error: class ToolError extends Error {
    constructor({ message, error, metadata }) {
      super(message);
      this._tag = "Tool.Error";
      this.name = "Tool.Error";
      this.error = error;
      this.metadata = metadata;
    }
  }
};
`;

const adapterSource = `
import { Effect } from "effect";
function adaptCtx(ctx) {
  const run = (fn) => (...args) => Effect.runPromise(fn(...args));
  const runReg = (fn) => (...args) =>
    Effect.runPromise(fn(...args)).then((reg) =>
      reg && reg.dispose && reg.dispose._eff ? { ...reg, dispose: () => Effect.runPromise(reg.dispose) } : reg,
    );
  return {
    ...ctx,
    rpc: ctx.rpc && { ...ctx.rpc, register: runReg(ctx.rpc.register) },
    shell: ctx.shell && { ...ctx.shell, hook: runReg(ctx.shell.hook) },
    permission: ctx.permission && { ...ctx.permission, hook: runReg(ctx.permission.hook) },
    tool: ctx.tool && { ...ctx.tool, hook: runReg(ctx.tool.hook), transform: runReg(ctx.tool.transform) },
    mcp: ctx.mcp && { ...ctx.mcp, transform: run(ctx.mcp.transform) },
    session: ctx.session && { ...ctx.session, hook: runReg(ctx.session.hook) },
    model: ctx.model && { ...ctx.model, list: run(ctx.model.list) },
  };
}
export function fromPromise(plugin) {
  return {
    id: plugin.id,
    effect: (ctx) => Effect.acquireRelease(
      Effect.tryPromise({ try: () => Promise.resolve(plugin.setup(adaptCtx(ctx))), catch: (e) => e }),
      (cleanup) => typeof cleanup === "function" ? Effect.promise(() => Promise.resolve(cleanup())) : Effect.void,
    ),
  };
}
`;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "effect") return { shortCircuit: true, url: "virtual:effect" };
    if (specifier === "@opencode/plugin/effect") return { shortCircuit: true, url: "virtual:plugin-effect" };
    if (specifier === "@opencode/plugin/promise/adapter") return { shortCircuit: true, url: "virtual:plugin-adapter" };
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url === "virtual:effect") return { shortCircuit: true, format: "module", source: effectSource };
    if (url === "virtual:plugin-effect") return { shortCircuit: true, format: "module", source: pluginEffectSource };
    if (url === "virtual:plugin-adapter") return { shortCircuit: true, format: "module", source: adapterSource };
    return nextLoad(url, context);
  },
});
"""


def _stage_bound_snapshot(dest: Path) -> Path:
    """Copy plugins/ and config/ into dest with a valid .published-source.json for fail-closed source-context.ts."""
    shutil.copytree(REPO / "plugins", dest / "plugins")
    shutil.copytree(REPO / "config", dest / "config")
    write_bound_snapshot_manifest(dest, checkout=REPO)
    return dest


def test_at_pb11_anthropic_cache_role_stateless_agent_header(tmp_path):
    """AT-PB11 (D2 stateless contract): anthropic-cache-role.ts stamps x-oc-agent solely from
    event.agent on proxied Anthropic requests, skips direct URLs and blank/absent agents,
    performs zero session.get reads, and never emits x-oc-lifetime-class."""
    snap = _stage_bound_snapshot(tmp_path / "pb11_snap")
    plugin_url = (snap / "plugins" / "anthropic-cache-role.ts").as_uri()
    js = (
        f"import * as mod from {json.dumps(plugin_url)};\n"
        "const Plugin = mod.default;\n"
        "if (mod.AGENT_HEADER !== 'x-oc-agent') throw new Error('expected AGENT_HEADER === x-oc-agent');\n"
        "if ('PROXY_AGENT_HEADER' in mod) throw new Error('PROXY_AGENT_HEADER must be retired');\n"
        "const hooks = [];\n"
        "let getCalls = 0;\n"
        "await Plugin.setup({\n"
        "  session: {\n"
        "    hook: async (name, fn, filter) => { hooks.push({ name, fn, filter }); },\n"
        "    get: async () => { getCalls++; throw new Error('stateless hook must never call session.get'); },\n"
        "  },\n"
        "});\n"
        "if (hooks.length !== 1 || hooks[0].name !== 'model.request' || hooks[0].filter?.providerID !== 'anthropic') {\n"
        "  throw new Error('unexpected hook registration: ' + JSON.stringify(hooks.map(h => [h.name, h.filter])));\n"
        "}\n"
        "const hook = hooks[0].fn;\n"
        "const mk = (agent, baseURL = 'http://127.0.0.1:4097/v1') => ({\n"
        "  sessionID: 'ses_test', agent, baseURL, model: { providerID: 'anthropic', id: 'claude-opus-5-5' }, headers: {},\n"
        "});\n"
        "const eManager = mk('manager');\n"
        "await hook(eManager);\n"
        "const eConductor = mk('conductor');\n"
        "await hook(eConductor);\n"
        "const eWorker = mk('quick-opus55-high');\n"
        "await hook(eWorker);\n"
        "const eBlank = mk('   ');\n"
        "await hook(eBlank);\n"
        "const eDirect = mk('manager', 'https://api.anthropic.com/v1');\n"
        "await hook(eDirect);\n"
        "console.log(JSON.stringify({\n"
        "  manager: eManager.headers,\n"
        "  conductor: eConductor.headers,\n"
        "  worker: eWorker.headers,\n"
        "  blank: eBlank.headers,\n"
        "  direct: eDirect.headers,\n"
        "  getCalls,\n"
        "}));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"anthropic-cache-role.ts probe failed: {proc.stderr}\n{proc.stdout}"
    res = json.loads(proc.stdout.strip())

    assert res["manager"] == {"x-oc-agent": "manager"}
    assert res["conductor"] == {"x-oc-agent": "conductor"}
    assert res["worker"] == {"x-oc-agent": "quick-opus55-high"}
    assert res["blank"] == {}
    assert res["direct"] == {}, f"direct non-proxy URL must stay untouched, got {res['direct']}"
    assert res["getCalls"] == 0
    for key in ("manager", "conductor", "worker", "blank", "direct"):
        assert "x-oc-lifetime-class" not in res[key]


def test_at_pb12_companion_schema_fail_closed_and_expected_plugins(tmp_path):
    """AT-PB12: companion-schema.ts throws CompanionSchemaError on corrupt/missing/wrong-schema
    JSON, and plugins/index.ts loads the exact COMPANION_EXPECTED_PLUGIN_IDS bundle (10 active
    children; companion-schema.ts is NOT a registered plugin)."""
    import opencode_server

    # Fail-closed check for companion-schema.ts on a bound temp broken config root.
    staged = tmp_path / "broken_repo"
    (staged / "config").mkdir(parents=True)
    shutil.copytree(REPO / "plugins", staged / "plugins")
    write_bound_snapshot_manifest(staged, checkout=REPO)
    (staged / "config" / "prompt_rules.json").write_text("{corrupt-json", encoding="utf-8")
    (staged / "config" / "command_memory_cap.json").write_text(
        json.dumps({"schema": "wrong-schema/99"}), encoding="utf-8"
    )

    cs_url = (staged / "plugins" / "companion-schema.ts").as_uri()
    js_fail = (
        f"import {{ CompanionSchemaError, resetSchemaCache, loadPromptRules, loadCommandMemoryCap, loadContextProfiles }} from {json.dumps(cs_url)};\n"
        "const results = {};\n"
        "for (const [label, fn] of [['corrupt', loadPromptRules], ['wrong_schema', loadCommandMemoryCap], ['missing', loadContextProfiles]]) {\n"
        "  resetSchemaCache();\n"
        "  try {\n"
        "    fn();\n"
        "    results[label] = 'NO_ERROR';\n"
        "  } catch (err) {\n"
        "    results[label] = err instanceof CompanionSchemaError ? 'CompanionSchemaError' : err?.name || String(err);\n"
        "  }\n"
        "}\n"
        "console.log(JSON.stringify(results));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_fail],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"companion-schema fail-closed probe failed: {proc.stderr}\n{proc.stdout}"
    assert json.loads(proc.stdout.strip()) == {
        "corrupt": "CompanionSchemaError",
        "wrong_schema": "CompanionSchemaError",
        "missing": "CompanionSchemaError",
    }

    # plugins/index.ts registers exact COMPANION_EXPECTED_PLUGIN_IDS (11 active children; companion-schema.ts is NOT a plugin).
    bundle_snap = _stage_bound_snapshot(tmp_path / "bundle_snap")
    index_url = (bundle_snap / "plugins" / "index.ts").as_uri()
    js_bundle = (
        _NODE_EFFECT_PRELUDE
        + "const { Effect } = await import('effect');\n"
        + f"const {{ default: Bundle }} = await import({json.dumps(index_url)});\n"
        + "let statusHandler;\n"
        + "const ctx = {\n"
        + "  session: { hook: () => Effect.succeed({ dispose: Effect.void }), get: () => Effect.succeed({ data: {} }), context: () => Effect.succeed({ data: [] }) },\n"
        + "  tool: { transform: () => Effect.succeed({ dispose: Effect.void }), hook: () => Effect.succeed({ dispose: Effect.void }) },\n"
        + "  permission: { hook: () => Effect.succeed({ dispose: Effect.void }) },\n"
        + "  mcp: { transform: () => Effect.void },\n"
        + "  shell: { hook: () => Effect.succeed({ dispose: Effect.void }) },\n"
        + "  model: { list: () => Effect.succeed([]) },\n"
        + "  integration: { connection: { active: () => Effect.succeed(undefined) } },\n"
        + "  event: { subscribe: () => ({ [Symbol.asyncIterator]: () => ({ next: async () => ({ done: true, value: undefined }) }) }) },\n"
        + "  rpc: {\n"
        + "    register: (def, impl) => Effect.sync(() => {\n"
        + "      if (def.id === 'opencode-companion.source') statusHandler = impl.status;\n"
        + "      return { events: { emit: async () => {} }, emit: async () => {}, dispose: Effect.void };\n"
        + "    }),\n"
        + "  },\n"
        + "};\n"
        + "let stInScope = null;\n"
        + "await Effect.runPromise(Effect.scoped(Effect.gen(function* () {\n"
        + "  yield* Bundle.effect(ctx);\n"
        + "  stInScope = yield* statusHandler();\n"
        + "})));\n"
        + "console.log(JSON.stringify({ plugins: stInScope.plugins, plugin_dir: stInScope.plugin_dir, has_tfo: 'turn_failure_observer' in stInScope, turn_failure_observer: stInScope.turn_failure_observer }));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_bundle],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "OC_STREAM_NATIVE_ROOT": str(tmp_path / "stream-bundle"),
        },
        check=False,
    )
    assert proc.returncode == 0, f"plugins/index.ts bundle load failed: {proc.stderr}\n{proc.stdout}"
    payload = json.loads(proc.stdout.strip())
    loaded_ids = payload["plugins"]
    assert len(loaded_ids) == len(opencode_server.COMPANION_EXPECTED_PLUGIN_IDS)
    assert set(loaded_ids) == set(opencode_server.COMPANION_EXPECTED_PLUGIN_IDS)
    assert "opencode-companion.billing-identity" not in loaded_ids
    assert "opencode-companion.retired-conductor-guard" not in loaded_ids
    assert payload["has_tfo"] is True, f"SOURCE_RPC status missing turn_failure_observer: {payload!r}"
    tfo = payload["turn_failure_observer"]
    assert isinstance(tfo, dict)
    assert set(tfo.keys()) == {"state", "plugin_dir", "owner_count", "last_error"}
    assert tfo["plugin_dir"] == payload["plugin_dir"]


def test_at_pb12_plugins_and_python_readers_cutover_and_readable_prose_boundary(tmp_path):
    """AT-PB12 (D2 surviving checks):
    - config/prompt_rules.json owns readable_prose.{rule, reminder} ONLY (NO gpt_match key).
    - plugins/readable-prose.ts loads rule/reminder via companion-schema.ts and GPT membership via
      config/models.json, applying the rule, reminder, and verbosity only to GPT models.
    - scripts/oc_prose_probe.py reads config/prompt_rules.json directly.
    - oc_common.context_profiles and oc_provider_check.py read JSON configs directly.
    - context-status.ts, relay-leg-guard.ts, and command-memory-cap.ts run on bound JSON configs."""
    import oc_common
    import oc_prose_probe
    import oc_provider_check
    import transport_routes as tr

    assert oc_prose_probe is not None

    # 1. readable-prose.ts + prompt_rules.json + oc_prose_probe.py.
    pr_path = REPO / "config" / "prompt_rules.json"
    assert pr_path.is_file(), f"missing {pr_path}"
    pr = json.loads(pr_path.read_text(encoding="utf-8"))
    assert pr.get("schema") == "prompt-rules/1"
    assert "gpt_match" not in pr and "gpt_match" not in (pr.get("readable_prose") or {}), (
        "config/prompt_rules.json must NOT contain gpt_match"
    )
    rule_text = pr["readable_prose"]["rule"]
    reminder_text = pr["readable_prose"]["reminder"]
    assert isinstance(rule_text, str) and "WORD SPACING IS REQUIRED" in rule_text
    assert isinstance(reminder_text, str) and "WORD BOUNDARY AUDIT" in reminder_text

    rp_src = (REPO / "plugins" / "readable-prose.ts").read_text(encoding="utf-8")
    assert "GPT_FAMILIES" in rp_src and "GPT_MODEL_IDS" in rp_src
    assert "companion-schema" in rp_src, "plugins/readable-prose.ts must load rule/reminder via companion-schema.ts"

    # oc_prose_probe.py reads config/prompt_rules.json directly (no export const regex scraper).
    probe_src = (SCRIPTS / "oc_prose_probe.py").read_text(encoding="utf-8")
    assert "export const" not in probe_src, "oc_prose_probe.py must retire its export const regex scraper"
    assert "prompt_rules.json" in probe_src

    # 2. oc_common.context_profiles + oc_provider_check.py + transport_routes.
    cp_path = REPO / "config" / "context_profiles.json"
    assert cp_path.is_file(), f"missing {cp_path}"
    cp_data = json.loads(cp_path.read_text(encoding="utf-8"))
    profiles = oc_common.context_profiles()
    expected_profiles = cp_data["profiles"] if isinstance(cp_data, dict) and "profiles" in cp_data else cp_data
    assert profiles == expected_profiles and len(profiles) >= 10

    pchk_src = (SCRIPTS / "oc_provider_check.py").read_text(encoding="utf-8")
    assert "ast.parse" not in pchk_src, "oc_provider_check.py must delete its AST proxy scraper"
    assert "<context-profiles>" not in pchk_src, "oc_provider_check.py must delete its TS profile scraper"
    assert not hasattr(oc_provider_check, "DIRECT_ON_PURPOSE"), "oc_provider_check.DIRECT_ON_PURPOSE must be deleted"
    assert tr.direct_on_purpose_map()["xai"] == "direct on purpose: a used-up Grok pool must reach the Sol fallback at once"

    # 3. Surviving plugins execute cleanly via companion-schema.ts in a bound snapshot in Node v24.
    snap = _stage_bound_snapshot(tmp_path / "plugins_snap")
    js_plugins = (
        _NODE_EFFECT_PRELUDE
        + "const { Effect } = await import('effect');\n"
        + f"const {{ default: ReadableProse, applyReadableProse, applyGptVerbosity, READABLE_PROSE_RULE, READABLE_PROSE_REMINDER }} = await import({json.dumps((snap / 'plugins' / 'readable-prose.ts').as_uri())});\n"
        + f"const {{ setupContextStatus }} = await import({json.dumps((snap / 'plugins' / 'context-status.ts').as_uri())});\n"
        + f"const {{ serviceRefusal }} = await import({json.dumps((snap / 'plugins' / 'relay-leg-guard.ts').as_uri())});\n"
        + f"const {{ setupCommandMemoryCap }} = await import({json.dumps((snap / 'plugins' / 'command-memory-cap.ts').as_uri())});\n"
        + "const rpHooks = [];\n"
        + "await ReadableProse.setup({\n"
        + "  session: { hook: async (name, fn, filter) => { rpHooks.push({ name, filter }); } },\n"
        + "  model: { list: async () => ({ data: [{ providerID: 'openai', id: 'gpt-6.2-sol', family: 'gpt-sol' }] }) },\n"
        + "});\n"
        + "const gptEvent = { model: { providerID: 'openai', id: 'gpt-6.2-sol' }, system: [], messages: [{ role: 'user', content: [{ type: 'text', text: 'hi' }] }], options: {} };\n"
        + "applyReadableProse(gptEvent);\n"
        + "applyGptVerbosity(gptEvent);\n"
        + "const claudeEvent = { model: { providerID: 'anthropic', id: 'claude-opus-5-5' }, system: [], messages: [{ role: 'user', content: [{ type: 'text', text: 'hi' }] }], options: {} };\n"
        + "applyReadableProse(claudeEvent);\n"
        + "applyGptVerbosity(claudeEvent);\n"
        + "let ctxTool;\n"
        + "await Effect.runPromise(setupContextStatus(\n"
        + "  { tool: { transform: (fn) => Effect.sync(() => { fn({ add: (def) => { ctxTool = def; } }); return { dispose: Effect.void }; }) } },\n"
        + "  {\n"
        + "    ocSh: '/tmp/fake-oc.sh',\n"
        + "    run: () => Effect.succeed({\n"
        + "      ok: true,\n"
        + "      data: { engine: 'opencode', role: 'worker', model: 'openai/gpt-6.2-sol', context_tokens: 100000, context_window: 872000, context_at: 1797417000 },\n"
        + "    }),\n"
        + "  },\n"
        + "));\n"
        + "const csOut = await Effect.runPromise(ctxTool.execute({}, { sessionID: 'ses_cs1' }));\n"
        + "const refRestart = serviceRefusal('bash scripts/restart_oc_server.sh --activate');\n"
        + "const refSystemctl = serviceRefusal('systemctl --user restart oc-engine');\n"
        + "const refSafe = serviceRefusal('pytest scripts/test_pb_p5_plugins_scrapers.py');\n"
        + "let capHooked = false;\n"
        + "await setupCommandMemoryCap({ shell: { hook: async () => { capHooked = true; } } });\n"
        + "console.log(JSON.stringify({\n"
        + "  rpHookCount: rpHooks.length,\n"
        + "  rpProvider: rpHooks.every(h => h.name === 'context' && h.filter?.providerID === 'openai'),\n"
        + "  gptApplied: gptEvent.system.some(p => p.text === READABLE_PROSE_RULE) && gptEvent.messages[0]?.content?.[0]?.text === READABLE_PROSE_REMINDER && gptEvent.options.textVerbosity === 'medium',\n"
        + "  claudeUntouched: claudeEvent.system.length === 0 && claudeEvent.messages.length === 1 && claudeEvent.options.textVerbosity === undefined,\n"
        + "  csOk: csOut?.metadata?.ok === true && csOut?.metadata?.window === 872000 && csOut?.metadata?.contextTokens === 100000 && typeof csOut?.content === 'string',\n"
        + "  refRestart: Boolean(refRestart),\n"
        + "  refSystemctl: Boolean(refSystemctl),\n"
        + "  refSafe,\n"
        + "  capHooked,\n"
        + "}));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_plugins],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"plugin runtime check failed: {proc.stderr}\n{proc.stdout}"
    res = json.loads(proc.stdout.strip())
    assert res["rpHookCount"] == 2 and res["rpProvider"] is True
    assert res["gptApplied"] is True and res["claudeUntouched"] is True
    assert res["csOk"] is True
    assert res["refRestart"] is True and res["refSystemctl"] is True and res["refSafe"] is None
    assert res["capHooked"] is True
