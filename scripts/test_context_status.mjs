// Isolated Effect-native tests for plugins/context-status.ts (zero live store, server, or $HOME touches).
import assert from "node:assert/strict"
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, realpathSync, rmSync, writeFileSync } from "node:fs"
import { registerHooks } from "node:module"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import test, { after, before } from "node:test"
import { fileURLToPath } from "node:url"

const REPO_ROOT = realpathSync(resolve(dirname(fileURLToPath(import.meta.url)), ".."))

const EFFECT_SOURCE = `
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
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) => Promise.resolve().then(() => fn(rt.signal)).catch((e) => Promise.reject(onErr ? onErr(e) : e))),
  map: (fn) => (eff) => make(async (rt) => fn(await eff.run(rt))),
  catch: (fn) => (eff) => make(async (rt) => {
    try { return await eff.run(rt) } catch (err) {
      if (err instanceof FiberInterrupted) throw err
      return await fn(err).run(rt)
    }
  }),
  uninterruptible: (eff) => make((rt) => eff.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })),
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

const PLUGIN_EFFECT_SOURCE = `
export const Tool = {
  Error: class ToolError extends Error {
    constructor({ message, error, metadata }) {
      super(message)
      this._tag = "Tool.Error"
      this.name = "Tool.Error"
      this.error = error
      this.metadata = metadata
    }
  }
}
`

let tmpView = null
let Effect = null
let ContextStatusPlugin = null
let setupContextStatus = null
let resolveProfile = null

before(async () => {
  tmpView = mkdtempSync(join(tmpdir(), "u9-9f-ctx-"))
  const pluginsDst = join(tmpView, "plugins")
  const configDst = join(tmpView, "config")
  mkdirSync(pluginsDst, { recursive: true })
  mkdirSync(configDst, { recursive: true })
  for (const name of readdirSync(join(REPO_ROOT, "plugins"))) {
    const src = join(REPO_ROOT, "plugins", name)
    if (name.endsWith(".ts") || name.endsWith(".json")) copyFileSync(src, join(pluginsDst, name))
  }
  for (const name of readdirSync(join(REPO_ROOT, "config"))) {
    const src = join(REPO_ROOT, "config", name)
    if (name.endsWith(".json") || name.endsWith(".toml")) copyFileSync(src, join(configDst, name))
  }
  const resolvedView = realpathSync(tmpView)
  writeFileSync(
    join(resolvedView, ".published-source.json"),
    JSON.stringify(
      {
        schema: 1,
        repository: "opencode-companion",
        remote: "origin",
        branch: "main",
        commit: "a".repeat(40),
        tree: "b".repeat(40),
        root: resolvedView,
        checkout: REPO_ROOT,
        mode: "checkout_local",
      },
      null,
      2,
    ) + "\n",
    "utf8",
  )

  registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier === "effect") return { shortCircuit: true, url: "virtual:effect" }
      if (specifier === "@opencode/plugin/effect") return { shortCircuit: true, url: "virtual:plugin-effect" }
      return nextResolve(specifier, context)
    },
    load(url, context, nextLoad) {
      if (url === "virtual:effect") return { shortCircuit: true, format: "module", source: EFFECT_SOURCE }
      if (url === "virtual:plugin-effect") return { shortCircuit: true, format: "module", source: PLUGIN_EFFECT_SOURCE }
      return nextLoad(url, context)
    },
  })

  ;({ Effect } = await import("effect"))
  const mod = await import(join(resolvedView, "plugins", "context-status.ts"))
  ContextStatusPlugin = mod.default
  setupContextStatus = mod.setupContextStatus
  resolveProfile = mod.resolveProfile
})

after(() => {
  if (tmpView) {
    rmSync(tmpView, { recursive: true, force: true })
    tmpView = null
  }
})

async function runDoor({
  sessionID = "ses_mock",
  agent = "mock-agent",
  args = {},
  doorAnswer,
  doorError,
  data = {},
} = {}) {
  const calls = []
  const row = {
    id: sessionID,
    engine: "claude",
    role: "primary",
    model: "openai/gpt-6.1-sol-fast",
    context_tokens: 200000,
    context_window: 872000,
    context_at: 1797368715,
    context_target: null,
    ...data,
  }
  const reply = doorAnswer ?? { ok: true, as_of: 1797368715, data: row }
  const snapshot = structuredClone(reply)
  let tool
  await Effect.runPromise(
    setupContextStatus(
      {
        tool: {
          transform: (fn) =>
            Effect.sync(() => {
              fn({ add: (def) => { tool = def } })
              return { dispose: Effect.void }
            }),
        },
      },
      {
        ocSh: "/fake/scripts/oc.sh",
        run: (command, argv) => {
          calls.push([command, [...argv]])
          if (doorError) return Effect.fail(doorError)
          return Effect.succeed(reply)
        },
      },
    ),
  )
  const result = await Effect.runPromise(tool.execute(args, { sessionID, agent }))
  assert.deepEqual(reply, snapshot, "context_status must not mutate door response")
  return {
    ...result,
    tool,
    calls,
    verdict: result.content.split("\n").find((line) => line.startsWith("verdict: ")),
  }
}

test("Effect-native plugin reads Room door fields with no output reserve and no price line", async () => {
  assert.equal(ContextStatusPlugin.id, "opencode-companion.context-status")
  assert.equal(typeof ContextStatusPlugin.effect, "function")
  assert.equal(ContextStatusPlugin.setup, undefined)

  const res = await runDoor({ data: { context_tokens: 200000, role: "primary", model: "openai/gpt-6.1-sol-fast" } })
  assert.deepEqual(res.calls, [["bash", ["/fake/scripts/oc.sh", "room", "session", "ses_mock", "--json"]]])
  assert.equal(res.content.split("\n")[0], "CONTEXT STATUS — session ses_mock")
  assert.match(res.verdict, /^verdict: OK:/)
  assert.equal(res.metadata.threshold, 0.65)
  assert.equal(res.metadata.thresholdTokens, Math.round(872000 * 0.65))
  assert.equal(res.metadata.window, 872000)
  assert.equal(res.metadata.windowSource, "room.session(context_window)")
  assert.equal(res.metadata.overThreshold, false)
  assert.equal(res.metadata.remainingTokens, 672000)
  assert.deepEqual(res.metadata.missing, [])
  assert.deepEqual(
    Object.keys(res.metadata).sort(),
    [
      "ok", "sessionID", "clock", "engine", "role", "model", "contextTokens", "contextWindow", "contextAt",
      "window", "windowSource", "profile", "threshold", "thresholdSource", "thresholdTokens", "percentUsed",
      "overThreshold", "remainingTokens", "headroomToThresholdTokens", "lastTurnOutcome", "missing",
    ].sort(),
  )
  assert.equal("price_line" in res.metadata.profile, false)
  for (const text of [res.content, res.tool.description, JSON.stringify(res.tool.input)]) {
    assert.doesNotMatch(text, /272|price line|cost-target|REVIEW\/JUDGMENT|threshold:0\.50|FIRST\/new dispatch/)
  }

  for (const [role, target, expectedVerdict] of [
    ["primary", 0.65, /^verdict: HANDOFF:/],
    ["worker", 0.70, /^verdict: LAND:/],
    ["conductor", 0.70, /^verdict: HANDOFF:/],
  ]) {
    const at = await runDoor({ data: { role, context_tokens: Math.round(872000 * target) } })
    assert.equal(at.metadata.threshold, target)
    assert.match(at.verdict, expectedVerdict)
  }
})

test("each call reports current UTC and New York clocks across midnight and DST, including on door refusal", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-11-17T07:52:00Z") })
  for (const [utc, local] of [
    ["2026-11-17T07:52:00Z", "2026-11-17 02:52:00 EST"],
    ["2026-07-04T00:05:00Z", "2026-07-03 20:05:00 EDT"],
    ["2026-03-08T06:59:59Z", "2026-03-08 01:59:59 EST"],
    ["2026-03-08T07:00:00Z", "2026-03-08 03:00:00 EDT"],
    ["2026-11-01T05:30:00Z", "2026-11-01 01:30:00 EDT"],
    ["2026-11-01T06:30:00Z", "2026-11-01 01:30:00 EST"],
  ]) {
    t.mock.timers.setTime(Date.parse(utc))
    const result = await runDoor()
    assert.deepEqual(result.metadata.clock, { utc: utc.replace("Z", ".000Z"), local, timezone: "America/New_York" })
    assert.equal(
      result.content.split("\n")[1],
      `current time: ${local} (America/New_York) · UTC: ${utc.replace("Z", ".000Z")}`,
    )
  }

  await assert.rejects(
    () => runDoor({ doorError: new Error("oc.sh exited 2") }),
    (err) => {
      assert.equal(err._tag, "Tool.Error")
      assert.equal(err.metadata.ok, false)
      assert.equal(err.metadata.errorCode, "room_door_failed")
      assert.equal(err.metadata.clock.local, "2026-11-01 01:30:00 EST")
      assert.match(err.message, /oc\.sh exited 2/)
      return true
    },
  )
})

test("explicit overrides beat Room context_target and context_window, and invalid args refuse by name", async () => {
  const stored = await runDoor({ data: { role: "worker", context_tokens: 320000, context_target: 0.35 } })
  assert.equal(stored.metadata.threshold, 0.35)
  assert.equal(stored.metadata.thresholdSource, "room.session(context_target)")
  assert.match(stored.verdict, /^verdict: LAND:/)

  const argWins = await runDoor({
    data: { role: "worker", context_tokens: 400000, context_target: 0.35 },
    args: { threshold: 0.50 },
  })
  assert.equal(argWins.metadata.threshold, 0.50)
  assert.equal(argWins.metadata.thresholdSource, "threshold(arg)")
  assert.equal(argWins.metadata.thresholdTokens, 436000)
  assert.match(argWins.verdict, /^verdict: OK:/)

  const winOverride = await runDoor({
    data: { role: "primary", context_tokens: 520000, context_window: 1000000 },
    args: { window_override: 800000 },
  })
  assert.equal(winOverride.metadata.window, 800000)
  assert.equal(winOverride.metadata.windowSource, "window_override(arg)")
  assert.equal(winOverride.metadata.thresholdTokens, 520000)
  assert.match(winOverride.verdict, /^verdict: HANDOFF:/)

  for (const badArgs of [
    { threshold: 0 },
    { threshold: 2 },
    { threshold: Number.NaN },
    { window_override: 0 },
    { window_override: -1 },
  ]) {
    await assert.rejects(
      () => runDoor({ args: badArgs }),
      (err) => err._tag === "Tool.Error" && err.metadata.errorCode === "invalid_argument",
    )
  }

  await assert.rejects(
    () => runDoor({ sessionID: "   " }),
    (err) => err._tag === "Tool.Error" && err.metadata.errorCode === "invalid_session_id",
  )
})

test("all three role classes map cleanly and unknown/null roles stay not known with zero inference", async () => {
  for (const role of ["worker", "helper", "seat", "base", "relay-leg", "manager_fork", "conductor_fork"]) {
    const at = await runDoor({
      agent: "conductor",
      data: { role, model: "claude-opus-5-5", context_window: 1000000, context_tokens: 650000 },
    })
    assert.equal(at.metadata.role, role)
    assert.equal(at.metadata.threshold, 0.65)
    assert.match(at.verdict, /^verdict: LAND:/)
  }
  for (const role of ["manager", "primary", "inbox", "desk", "allocator"]) {
    const at = await runDoor({
      data: { role, parent: "ses_parent", model: "claude-opus-5-5", context_window: 1000000, context_tokens: 600000 },
    })
    assert.equal(at.metadata.role, role)
    assert.equal(at.metadata.threshold, 0.60)
    assert.match(at.verdict, /^verdict: HANDOFF:/)
  }
  const cond = await runDoor({
    data: { role: "conductor", model: "claude-opus-5-5", context_window: 1000000, context_tokens: 700000 },
  })
  assert.equal(cond.metadata.threshold, 0.70)
  assert.match(cond.verdict, /^verdict: HANDOFF:/)

  for (const unknownRole of [null, "unrecognized_role"]) {
    const res = await runDoor({
      agent: "conductor",
      data: { role: unknownRole, parent: "ses_parent", model: "claude-opus-5-5", context_window: 1000000, context_tokens: 200000 },
    })
    assert.equal(res.metadata.threshold, null)
    assert.match(res.verdict, /^verdict: NOT KNOWN:/)
  }

  // Explicit threshold override when role is null gives TARGET REACHED (never guesses LAND vs HANDOFF).
  const targetOnly = await runDoor({
    data: { role: null, model: null, context_window: 1000000, context_tokens: 550000 },
    args: { threshold: 0.50 },
  })
  assert.equal(targetOnly.metadata.overThreshold, true)
  assert.match(targetOnly.verdict, /^verdict: TARGET REACHED:/)
})

test("exact-ids non-fallback profile policy forbids regex, fallback row, and profile.window", async () => {
  // Exact ids match with optional #variant and provider prefix.
  assert.equal(resolveProfile("openai/gpt-6.2-sol#high")?.name, "GPT-6.2 Sol and Astra")
  assert.equal(resolveProfile("custom-provider/claude-opus-5-5")?.name, "Claude Opus 5.5")
  // Regex-matching or uncatalogued names return null (never regex match, never fallback:true row).
  assert.equal(resolveProfile("grok-4-custom"), null)
  assert.equal(resolveProfile("gpt-6-custom"), null)
  assert.equal(resolveProfile("unknown-model"), null)
  assert.equal(resolveProfile(null), null)

  // OpenCode null fill on models carrying window in context_profiles.json: NEVER 1M, NEVER profile.window, NEVER 0/OK.
  for (const model of ["grok-4.7", "glm-5.4", "gpt-6.2-sol", null]) {
    const res = await runDoor({
      data: {
        engine: "opencode",
        role: "worker",
        model,
        context_tokens: null,
        context_window: null,
        context_at: null,
      },
    })
    assert.equal(res.metadata.window, null)
    assert.equal(res.metadata.windowSource, "not known")
    assert.equal(res.metadata.contextTokens, null)
    assert.equal(res.metadata.overThreshold, null)
    assert.match(res.verdict, /^verdict: NOT KNOWN:/)
    assert.doesNotMatch(res.content, /1,000,000|872,000|500,000|verdict: OK/)
  }
})

test("Room door {ok: false} errors and malformed replies refuse loudly by name", async () => {
  for (const [doorAnswer, expectedCode, expectedPattern] of [
    [{ ok: false, error: { code: "not_found", message: "session not found: ses_missing" } }, "not_found", /ses_missing/],
    [{ ok: false, error: { code: "unknown_coverage", message: "sessions table absent" } }, "unknown_coverage", /sessions table absent/],
    ["not-an-object", "room_door_malformed", /boolean ok/],
    [{ ok: true, data: "not-an-object" }, "room_door_malformed", /missing data object/],
  ]) {
    await assert.rejects(
      () => runDoor({ doorAnswer }),
      (err) => {
        assert.equal(err._tag, "Tool.Error")
        assert.equal(err.metadata.ok, false)
        assert.equal(err.metadata.errorCode, expectedCode)
        assert.match(err.message, expectedPattern)
        return true
      },
    )
  }
})
