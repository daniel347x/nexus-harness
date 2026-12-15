// Effect-native delete guard tests (plugins/delete-guard.ts).
// Runs strictly in tmpdir with zero live server, model launch, or destructive command.
import assert from "node:assert/strict"
import test, { after } from "node:test"
import { copyFileSync, mkdtempSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs"
import { registerHooks } from "node:module"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const SCRIPTS = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(SCRIPTS, "..")
const VECTORS = JSON.parse(readFileSync(join(SCRIPTS, "fixtures/delete_guard_vectors.json"), "utf8"))
const ENV = VECTORS.environment
const expand = (value) =>
  Array.isArray(value)
    ? value.map(expand)
    : typeof value === "string"
      ? value.replaceAll("@REPOS@", ENV.repos_root).replaceAll("@HOME@", ENV.home)
      : value

// Minimal test-only Effect 4.1.0 & @opencode/plugin/effect runtime harness (shadows no repository module).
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
      const val = yielded && yielded._eff ? await yielded.run(rt) : await yielded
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

function stageBoundSnapshot() {
  const root = mkdtempSync(join(tmpdir(), "delete-guard-snapshot-"))
  mkdirSync(join(root, "plugins"), { recursive: true })
  mkdirSync(join(root, "config"), { recursive: true })
  for (const name of readdirSync(join(REPO, "plugins"))) {
    const src = join(REPO, "plugins", name)
    if (statSync(src).isFile()) copyFileSync(src, join(root, "plugins", name))
  }
  for (const name of readdirSync(join(REPO, "config"))) {
    const src = join(REPO, "config", name)
    if (statSync(src).isFile()) copyFileSync(src, join(root, "config", name))
  }
  symlinkSync(join(REPO, "scripts"), join(root, "scripts"))
  writeFileSync(
    join(root, ".published-source.json"),
    JSON.stringify({
      schema: 1,
      repository: "opencode-companion",
      remote: "origin",
      branch: "main",
      root: resolve(root),
      checkout: REPO,
      commit: "a".repeat(40),
      tree: "b".repeat(40),
      mode: "published",
    }),
    "utf8",
  )
  return root
}

const SNAPSHOT = stageBoundSnapshot()
process.on("exit", () => rmSync(SNAPSHOT, { recursive: true, force: true }))
after(() => rmSync(SNAPSHOT, { recursive: true, force: true }))

const { Effect } = await import("effect")
const { Tool } = await import("@opencode/plugin/effect")
const mod = await import(join(SNAPSHOT, "plugins", "delete-guard.ts"))
const Plugin = mod.default
const { BRIDGE_FAILED, PREFILTER, bridge, effectDeleteGuard, readMode, startFolder } = mod

const runEff = (eff) => Effect.runPromise(eff)

function makeCtx(sessions = {
  ses_child: { id: "ses_child", parentID: "ses_parent", location: { directory: "/work/tree" }, metadata: { kind: "helper", launcher: "legacy" } },
  ses_parent: { id: "ses_parent", location: { directory: "/work/root" } },
}) {
  const hooks = {}
  const forbidden = []
  return {
    hooks,
    forbidden,
    ctx: {
      location: { directory: "/elsewhere" },
      session: {
        get: ({ sessionID }) => {
          const value = sessions[sessionID]
          if (value instanceof Error) return Effect.fail(value)
          return Effect.succeed(value)
        },
      },
      tool: {
        hook: (name, callback) => {
          hooks[name] = callback
          return Effect.succeed({ dispose: Effect.void })
        },
      },
      permission: {
        hook: (name) => {
          forbidden.push(`permission.${name}`)
          return Effect.fail(new Error("permission.hook must never be registered"))
        },
      },
    },
  }
}

async function runBefore(hooks, command, { sessionID = "ses_child", id = "call_1", extra = {} } = {}) {
  const event = { tool: "shell", id, sessionID, messageID: "msg_1", input: { command, ...extra } }
  try {
    await runEff(hooks["execute.before"](event))
    return { allowed: true }
  } catch (err) {
    assert.ok(err instanceof Tool.Error, `expected Tool.Error, got ${err}`)
    return { allowed: false, message: err.message }
  }
}

test("Effect-native plugin export registers only execute.before with zero permission/after hooks or sidecar helpers", async () => {
  assert.equal(Plugin.id, "opencode-companion.delete-guard")
  assert.equal(Plugin.effect, effectDeleteGuard)
  assert.equal(Plugin.setup, undefined)
  assert.equal(mod.statePath, undefined)
  assert.equal(mod.processJSON, undefined)

  const f = makeCtx()
  await runEff(Plugin.effect(f.ctx))
  assert.deepEqual(Object.keys(f.hooks), ["execute.before"])
  assert.deepEqual(f.forbidden, [])
})

test("the prefilter is the Python check's, character for character", () => {
  const python = readFileSync(join(SCRIPTS, "claude_headless/delete_guard.py"), "utf8")
  const call = python.slice(python.indexOf("PREFILTER = re.compile("), python.indexOf(", re.I)", python.indexOf("PREFILTER = re.compile(")))
  const source = [...call.matchAll(/r'([^']*)'/g)].map((m) => m[1]).join("")
  assert.equal(PREFILTER.source, source)
  assert.equal(PREFILTER.flags, "i")
})

test("every vector the guard refuses holds a delete token the plugin sees", () => {
  for (const vector of VECTORS.vectors) {
    if (vector.expect === "refuse") assert.ok(PREFILTER.test(expand(vector.command)), vector.id)
  }
})

test("the shared vectors pass through the plugin's real Effect runScopedJSON bridge (judge only)", async () => {
  // Run real claude_headless.delete_guard.judge through plugins/index.ts's real runScopedJSON
  // (scripts/oc_delete_guard.py itself is Unit 8 8h's pending seam on this base).
  const bridgeScript = join(SNAPSHOT, "test_bridge_runner.py")
  writeFileSync(
    bridgeScript,
    [
      "import json, sys",
      `sys.path.insert(0, ${JSON.stringify(SCRIPTS)})`,
      "from claude_headless import delete_guard as guard",
      "req = json.loads(sys.stdin.read() or '{}')",
      "env_d = req.get('environment')",
      "env = guard.Env(home=env_d['home'], repos=env_d['repos']) if env_d else None",
      "refusal = guard.judge(req.get('command'), req.get('cwd'), env, approved=req.get('approved'))",
      "print(json.dumps({'refuse': bool(refusal), 'refusal': refusal.record() if refusal else None}))",
    ].join("\n") + "\n",
    "utf8",
  )
  for (const vector of VECTORS.vectors) {
    const answer = await runEff(
      bridge(
        {
          command: expand(vector.command),
          cwd: expand(vector.cwd),
          judge_only: true,
          ...(vector.approved ? { approved: expand(vector.approved) } : {}),
          environment: { home: ENV.home, repos: ENV.repos_root },
        },
        { scriptPath: bridgeScript },
      ),
    )
    assert.equal(answer.refuse ? "refuse" : "allow", vector.expect, `${vector.id}: ${vector.why}`)
  }
})

test("readMode reads static config/delete-guard.json only and throws fail-closed on missing or malformed config", (t) => {
  const dir = mkdtempSync(join(tmpdir(), "delete-guard-config-"))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  assert.equal(readMode(join(REPO, "config/delete-guard.json")), "enforce")

  const shadowCfg = join(dir, "shadow.json")
  writeFileSync(shadowCfg, JSON.stringify({ mode: "shadow" }))
  assert.equal(readMode(shadowCfg), "shadow")

  const broken = join(dir, "broken.json")
  writeFileSync(broken, "{not json")
  assert.throws(() => readMode(broken), /not valid JSON/)

  const badMode = join(dir, "bad-mode.json")
  writeFileSync(badMode, JSON.stringify({ mode: "bogus" }))
  assert.throws(() => readMode(badMode), /mode must be one of/)

  assert.throws(() => readMode(join(dir, "missing.json")), /cannot read/)
})

test("the start folder resolves workdir relative to session location directory and expands ~", () => {
  assert.equal(startFolder(undefined, "/work/tree"), "/work/tree")
  assert.equal(startFolder("sub/../x", "/work/tree"), "/work/tree/x")
  assert.equal(startFolder("/abs", "/work/tree"), "/abs")
  assert.ok(startFolder("~/a", "/work").endsWith("/a"))
  assert.equal(startFolder("rel", undefined), null)
})

test("enforce: direct and nested execute.before reject with Tool.Error and send parentID chain without session.metadata", async () => {
  const f = makeCtx()
  const requests = []
  await runEff(
    Plugin.effect(f.ctx, {
      mode: () => "enforce",
      bridge: (request) => {
        requests.push(request)
        return Effect.succeed({ deny: true, message: "Refused by the delete guard: x", outcome: "refused" })
      },
    }),
  )

  const direct = await runBefore(f.hooks, 'rm -rf "$HOME"', { id: "call_outer", extra: { workdir: "sub" } })
  assert.equal(direct.allowed, false)
  assert.equal(direct.message, "Refused by the delete guard: x")
  assert.deepEqual(requests[0], {
    command: 'rm -rf "$HOME"',
    cwd: "/work/tree/sub",
    session: "ses_child",
    chain: ["ses_child", "ses_parent"],
    backend: "opencode",
  })
  assert.equal("context" in requests[0], false, "legacy metadata context bag must not be sent")

  // Nested tool.call runs execute.before on its own call id and rejects directly.
  const nested = await runBefore(f.hooks, 'rm -rf "$HOME"', { id: "call_nested_99" })
  assert.equal(nested.allowed, false)
  assert.equal(nested.message, "Refused by the delete guard: x")
})

test("no delete token, mode off, another tool, or allowed bridge answer passes without refusal", async () => {
  const f = makeCtx()
  const requests = []
  let current = "enforce"
  await runEff(
    Plugin.effect(f.ctx, {
      mode: () => current,
      bridge: (request) => {
        requests.push(request)
        return Effect.succeed({ deny: false, message: null, outcome: "pass" })
      },
    }),
  )
  assert.equal((await runBefore(f.hooks, "git status && ls")).allowed, true)
  assert.equal(requests.length, 0)
  assert.equal((await runBefore(f.hooks, "rm -rf /tmp/x")).allowed, true)
  assert.equal(requests.length, 1)
  current = "off"
  assert.equal((await runBefore(f.hooks, 'rm -rf "$HOME"')).allowed, true)
  assert.equal(requests.length, 1)
  await runEff(f.hooks["execute.before"]({ tool: "read", id: "call_r", sessionID: "ses_child", input: { command: "rm -rf /" } }))
  assert.equal(requests.length, 1)
})

test("failed bridge, malformed answer, unreadable config, and session error fail closed in enforce and log visibly in shadow", async () => {
  const warns = []
  const origWarn = console.warn
  console.warn = (msg) => warns.push(String(msg))
  try {
    // 1. Bridge failure refuses in enforce and logs visibly without refusing in shadow.
    for (const [mode, expectAllowed] of [["enforce", false], ["shadow", true]]) {
      warns.length = 0
      const f = makeCtx()
      await runEff(
        Plugin.effect(f.ctx, {
          mode: () => mode,
          bridge: () => Effect.fail(new Error("python3 missing")),
        }),
      )
      const res = await runBefore(f.hooks, 'rm -rf "$HOME"')
      assert.equal(res.allowed, expectAllowed, mode)
      if (!expectAllowed) assert.ok(res.message.includes(BRIDGE_FAILED) && res.message.includes("python3 missing"))
      assert.ok(warns.some((w) => w.includes("python3 missing")), `must log visibly in ${mode}`)
    }

    // 2. Unreadable config fails closed with Tool.Error (never defaults to off).
    warns.length = 0
    const fCfg = makeCtx()
    await runEff(Plugin.effect(fCfg.ctx, { configPath: "/nonexistent/delete-guard.json" }))
    const cfgRes = await runBefore(fCfg.hooks, 'rm -rf "$HOME"')
    assert.equal(cfgRes.allowed, false)
    assert.match(cfgRes.message, /cannot read config\/delete-guard\.json/)
    assert.ok(warns.some((w) => w.includes("cannot read mode")))

    // 3. Session lineage error fails closed in enforce and logs visibly without refusing in shadow.
    for (const [mode, expectAllowed] of [["enforce", false], ["shadow", true]]) {
      warns.length = 0
      const fSes = makeCtx({ ses_child: new Error("session lookup failed") })
      await runEff(Plugin.effect(fSes.ctx, { mode: () => mode, bridge: () => Effect.succeed({ deny: false }) }))
      const res = await runBefore(fSes.hooks, 'rm -rf "$HOME"')
      assert.equal(res.allowed, expectAllowed, mode)
      assert.ok(warns.some((w) => w.includes("session lookup failed")))
    }

    // 4. Shadow mode logs would_refuse visibly and never refuses.
    warns.length = 0
    const fShadow = makeCtx()
    await runEff(
      Plugin.effect(fShadow.ctx, {
        mode: () => "shadow",
        bridge: () => Effect.succeed({ deny: false, message: null, outcome: "would_refuse" }),
      }),
    )
    assert.equal((await runBefore(fShadow.hooks, 'rm -rf "$HOME"')).allowed, true)
    assert.ok(warns.some((w) => w.includes("would_refuse")))
  } finally {
    console.warn = origWarn
  }
})
