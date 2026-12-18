// Effect-native delete guard tests (plugins/delete-guard.ts).
// Runs strictly in tmpdir with zero live server, model launch, or destructive command.
import assert from "node:assert/strict"
import test, { after } from "node:test"
import { execFileSync } from "node:child_process"
import { copyFileSync, mkdtempSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs"
import { registerHooks } from "node:module"
import { homedir, tmpdir } from "node:os"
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
const { BRIDGE_FAILED, PREFILTER, bridge, effectDeleteGuard, startFolder } = mod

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
    if (vector.code) {
      assert.equal(answer.refusal?.code, vector.code, `${vector.id}: ${vector.why}`)
    }
  }
})

test("plugins/delete-guard.ts delegates mode to the bridge and drops static config/delete-guard.json mode reading", () => {
  assert.equal(mod.readMode, undefined)
  const cfg = JSON.parse(readFileSync(join(REPO, "config/delete-guard.json"), "utf8"))
  assert.equal("mode" in cfg, false)
})

test("the start folder resolves workdir relative to session location directory and expands ~", () => {
  assert.equal(startFolder(undefined, "/work/tree"), "/work/tree")
  assert.equal(startFolder("sub/../x", "/work/tree"), "/work/tree/x")
  assert.equal(startFolder("/abs", "/work/tree"), "/abs")
  assert.ok(startFolder("~/a", "/work").endsWith("/a"))
  assert.equal(startFolder("rel", undefined), null)
})

test("enforce: direct and nested execute.before reject with Tool.Error and send parentID chain and call_id without session.metadata", async () => {
  const f = makeCtx()
  const requests = []
  await runEff(
    Plugin.effect(f.ctx, {
      bridge: (request) => {
        requests.push(request)
        return Effect.succeed({ deny: true, mode: "enforce", message: "Refused by the delete guard: x", outcome: "refused" })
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
    call_id: "call_outer",
  })
  assert.equal("context" in requests[0], false, "legacy metadata context bag must not be sent")

  // Nested tool.call runs execute.before on its own call id and rejects directly.
  const nested = await runBefore(f.hooks, 'rm -rf "$HOME"', { id: "call_nested_99" })
  assert.equal(nested.allowed, false)
  assert.equal(nested.message, "Refused by the delete guard: x")
  assert.equal(requests[1].call_id, "call_nested_99")
})

test("no delete token, mode off via bridge, another tool, or allowed bridge answer passes without refusal", async () => {
  const f = makeCtx()
  const requests = []
  let current = "enforce"
  await runEff(
    Plugin.effect(f.ctx, {
      bridge: (request) => {
        requests.push(request)
        return Effect.succeed({ deny: false, mode: current, message: null, outcome: "pass" })
      },
    }),
  )
  assert.equal((await runBefore(f.hooks, "git status && ls")).allowed, true)
  assert.equal(requests.length, 0)
  assert.equal((await runBefore(f.hooks, "rm -rf /tmp/x")).allowed, true)
  assert.equal(requests.length, 1)
  current = "off"
  assert.equal((await runBefore(f.hooks, 'rm -rf "$HOME"')).allowed, true)
  assert.equal(requests.length, 2)
  await runEff(f.hooks["execute.before"]({ tool: "read", id: "call_r", sessionID: "ses_child", input: { command: "rm -rf /" } }))
  assert.equal(requests.length, 2)
})

test("failed bridge fails closed, session error delegates to bridge unknown_coverage, and shadow logs visibly without denying", async () => {
  const warns = []
  const origWarn = console.warn
  console.warn = (msg) => warns.push(String(msg))
  try {
    // 1. Bridge failure always fails closed via Tool.Error (mode is not known when bridge fails).
    warns.length = 0
    const f = makeCtx()
    await runEff(
      Plugin.effect(f.ctx, {
        bridge: () => Effect.fail(new Error("python3 missing")),
      }),
    )
    const res = await runBefore(f.hooks, 'rm -rf "$HOME"')
    assert.equal(res.allowed, false)
    assert.ok(res.message.includes(BRIDGE_FAILED) && res.message.includes("python3 missing"))
    assert.ok(warns.some((w) => w.includes("python3 missing")))

    // 2. Malformed bridge answer also fails closed via Tool.Error.
    warns.length = 0
    const fBad = makeCtx()
    await runEff(Plugin.effect(fBad.ctx, { bridge: () => Effect.succeed({ bad: true }) }))
    const badRes = await runBefore(fBad.hooks, 'rm -rf "$HOME"')
    assert.equal(badRes.allowed, false)
    assert.ok(badRes.message.includes("malformed bridge response"))

    // 3. Session lineage error forwards unknown_coverage context to bridge so enforce denies and shadow logs without denying.
    for (const [mode, expectAllowed, bridgeAnswer] of [
      ["enforce", false, { deny: true, mode: "enforce", outcome: "refused_unknown_coverage", message: "Refused by the delete guard: lineage" }],
      ["shadow", true, { deny: false, mode: "shadow", outcome: "would_refuse_unknown_coverage", message: null }],
    ]) {
      warns.length = 0
      const seen = []
      const fSes = makeCtx({ ses_child: new Error("session lookup failed") })
      await runEff(
        Plugin.effect(fSes.ctx, {
          bridge: (req) => {
            seen.push(req)
            return Effect.succeed(bridgeAnswer)
          },
        }),
      )
      const sesRes = await runBefore(fSes.hooks, 'rm -rf "$HOME"')
      assert.equal(sesRes.allowed, expectAllowed, mode)
      assert.equal(seen.length, 1)
      assert.deepEqual(seen[0].context, { coverage: "unknown_coverage", message: "session lookup failed" })
      assert.ok(warns.some((w) => w.includes("session lookup failed")))
    }

    // 4. Shadow mode logs would_refuse visibly and never refuses.
    warns.length = 0
    const fShadow = makeCtx()
    await runEff(
      Plugin.effect(fShadow.ctx, {
        bridge: () => Effect.succeed({ deny: false, mode: "shadow", message: null, outcome: "would_refuse" }),
      }),
    )
    assert.equal((await runBefore(fShadow.hooks, 'rm -rf "$HOME"')).allowed, true)
    assert.ok(warns.some((w) => w.includes("would_refuse")))
  } finally {
    console.warn = origWarn
  }
})

test("O21 hook env forwarding strips CC/AGY/stale identity vars and sets OPENCODE_SESSION_ID + call_id cleanly", async () => {
  const seen = []
  const f = makeCtx()
  const poisonedBaseEnv = {
    ...process.env,
    CC_CONTEXT_EXECUTION_ID: "cc-poison",
    CC_CONTEXT_GENERATION: "7",
    CC_CONTEXT_BINDING: "cc-secret",
    AGY_CONTEXT_EXECUTION_ID: "agy-poison",
    AGY_CONTEXT_GENERATION: "3",
    AGY_CONTEXT_BINDING: "agy-secret",
    OPENCODE_SESSION_ID: "ses_stale",
  }
  await runEff(
    Plugin.effect(f.ctx, {
      baseEnv: poisonedBaseEnv,
      bridge: (request, env) => {
        seen.push({ request, env })
        return Effect.succeed({ deny: false, mode: "enforce", message: null, outcome: "pass" })
      },
    }),
  )

  // Normal event.id + event.sessionID
  await runBefore(f.hooks, "rm -rf /tmp/ok", { sessionID: "ses_child", id: "call_o21_1" })
  assert.equal(seen.length, 1)
  assert.equal(seen[0].request.call_id, "call_o21_1")
  assert.equal(seen[0].env.OPENCODE_SESSION_ID, "ses_child")
  for (const forbidden of [
    "CC_CONTEXT_EXECUTION_ID",
    "CC_CONTEXT_GENERATION",
    "CC_CONTEXT_BINDING",
    "AGY_CONTEXT_EXECUTION_ID",
    "AGY_CONTEXT_GENERATION",
    "AGY_CONTEXT_BINDING",
  ]) {
    assert.equal(seen[0].env[forbidden], undefined, `${forbidden} must be stripped`)
  }

  // Blank event.id falls back to event.callID; missing sessionID omits OPENCODE_SESSION_ID (never leaks stale env).
  await runEff(
    f.hooks["execute.before"]({
      tool: "shell",
      id: "   ",
      callID: "call_alt_2",
      sessionID: "",
      messageID: "msg_1",
      input: { command: "rm -rf /tmp/ok" },
    }),
  )
  assert.equal(seen.length, 2)
  assert.equal(seen[1].request.call_id, "call_alt_2")
  assert.equal(seen[1].env.OPENCODE_SESSION_ID, undefined, "blank sessionID must never inherit stale OPENCODE_SESSION_ID")
})

test("joined real OpenCode O21 delete-guard: plugins/delete-guard.ts -> runScopedJSON -> real scripts/oc_delete_guard.py commits I-3 notice", async () => {
  const root = mkdtempSync(join(tmpdir(), "delete-guard-o21-e2e-"))
  try {
    const dbPath = join(root, "engine.sqlite3")
    const decisionsDir = join(root, "decisions")
    mkdirSync(decisionsDir, { recursive: true })

    // Seed private tmp SQLite store with state + operations schemas, enforce mode, and OpenCode session ses_oc_dg.
    execFileSync(
      "python3",
      [
        "-c",
        `
import sys
sys.path.insert(0, ${JSON.stringify(SCRIPTS)})
from engine.operations import ensure as operations_ensure, set_delete_guard_mode
from engine.state import schema as state_schema
from engine.store import Store

store = Store.open(${JSON.stringify(dbPath)}, create=True)
try:
    state_schema.ensure(store)
    operations_ensure(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, seat, holds_seat, seat_number, covered_seq, close_on_done) "
            "VALUES ('mgr-dg-1', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, seat, holds_seat, seat_number, covered_seq, close_on_done) "
            "VALUES ('desk-dg-1', 'opencode', 'standing', 'role:desk', 1, 1, 0, 0)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_oc_dg', 'opencode', 'worker', 0, 0, 0)"
        )
    set_delete_guard_mode(store, mode="enforce", expected_version=0, caller="mgr-dg-1", env={}, now=100.0)
finally:
    store.close()
`,
      ],
      { encoding: "utf8" },
    )

    // Real bridge wrapper runs real scripts/oc_delete_guard.py::main(["bridge", "--db", ..., "--decisions-dir", ...])
    // inside the exact child environment produced by plugins/index.ts::runScopedJSON + opencodeSessionEnv.
    const bridgeWrapper = join(root, "real_bridge_wrapper.py")
    writeFileSync(
      bridgeWrapper,
      [
        "import sys",
        `sys.path.insert(0, ${JSON.stringify(SCRIPTS)})`,
        "import oc_delete_guard",
        `raise SystemExit(oc_delete_guard.main(["bridge", "--db", ${JSON.stringify(dbPath)}, "--decisions-dir", ${JSON.stringify(decisionsDir)}]))`,
      ].join("\n") + "\n",
      "utf8",
    )

    const queryNotices = () =>
      JSON.parse(
        execFileSync(
          "python3",
          [
            "-c",
            `
import json, sys
sys.path.insert(0, ${JSON.stringify(SCRIPTS)})
from engine.store import Store
store = Store.reader(${JSON.stringify(dbPath)})
try:
    rows = [dict(r) for r in store.read("SELECT id, kind, sender, \\"to\\", delivery, key, body FROM messages ORDER BY id ASC")]
    print(json.dumps(rows))
finally:
    store.close()
`,
          ],
          { encoding: "utf8" },
        ),
      )

    const f = makeCtx({
      ses_oc_dg: { id: "ses_oc_dg", location: { directory: "/tmp" } },
    })
    const poisonedBaseEnv = {
      ...process.env,
      CC_CONTEXT_EXECUTION_ID: "cc-poison-dg",
      AGY_CONTEXT_EXECUTION_ID: "agy-poison-dg",
      OPENCODE_SESSION_ID: "ses_stale_dg",
    }
    await runEff(
      Plugin.effect(f.ctx, {
        scriptPath: bridgeWrapper,
        baseEnv: poisonedBaseEnv,
      }),
    )

    // 1. Denied delete throws Tool.Error AND commits I-3 notice delete-guard:ses_oc_dg:call_dg_1 to role:desk.
    const r1 = await runBefore(f.hooks, 'rm -rf "$HOME"', { sessionID: "ses_oc_dg", id: "call_dg_1" })
    assert.equal(r1.allowed, false)
    assert.match(r1.message, /Refused by the delete guard/)
    let notices = queryNotices()
    assert.equal(notices.length, 1)
    assert.equal(notices[0].key, "delete-guard:ses_oc_dg:call_dg_1")
    assert.equal(notices[0].sender, "ses_oc_dg")
    assert.equal(notices[0].to, "role:desk")
    assert.equal(notices[0].kind, "notice")
    assert.equal(notices[0].delivery, "queue")

    // 2. Retry of identical call_dg_1 still denies and deduplicates on the same key (still 1 row).
    const r1Dup = await runBefore(f.hooks, 'rm -rf "$HOME"', { sessionID: "ses_oc_dg", id: "call_dg_1" })
    assert.equal(r1Dup.allowed, false)
    assert.equal(queryNotices().length, 1)

    // 3. New call_dg_2 for the same command denies and commits a second distinct notice.
    const r2 = await runBefore(f.hooks, 'rm -rf "$HOME"', { sessionID: "ses_oc_dg", id: "call_dg_2" })
    assert.equal(r2.allowed, false)
    notices = queryNotices()
    assert.equal(notices.length, 2)
    assert.deepEqual(
      notices.map((n) => n.key),
      ["delete-guard:ses_oc_dg:call_dg_1", "delete-guard:ses_oc_dg:call_dg_2"],
    )

    // 4. Managed store delete denies via Tool.Error with purge hint, emits zero 'denial notice not sent' warnings, and commits zero new Desk notices.
    const warns = []
    const origWarn = console.warn
    console.warn = (msg) => warns.push(String(msg))
    try {
      const managedScratch = `${homedir()}/.gemini/antigravity-cli/brain/58fc/scratch`
      const rManaged = await runBefore(f.hooks, `rm -rf "${managedScratch}"`, {
        sessionID: "ses_oc_dg",
        id: "call_dg_managed",
      })
      assert.equal(rManaged.allowed, false)
      assert.ok(rManaged.message.includes("oc.sh history purge --key K [--apply]"), rManaged.message)
      assert.equal(rManaged.message.includes("oc.sh backup decide"), false, rManaged.message)
      assert.equal(rManaged.message.includes('oc.sh ask "role:desk"'), false, rManaged.message)
    } finally {
      console.warn = origWarn
    }
    assert.equal(warns.some((w) => w.includes("denial notice not sent")), false, warns.join("\n"))
    assert.equal(queryNotices().length, 2)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
