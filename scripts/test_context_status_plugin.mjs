// Failing-first real-module tests for Split A plugins/context-status.ts ([ap:OTCZEW] rev 4, [ap:6H8PMU] §6.3 #2).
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
let setupContextStatus = null

before(async () => {
  tmpView = mkdtempSync(join(tmpdir(), "split-a-ctx-"))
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
  setupContextStatus = mod.setupContextStatus
})

after(() => {
  if (tmpView) {
    rmSync(tmpView, { recursive: true, force: true })
    tmpView = null
  }
})

async function runDoor({ sessionID = "ses_oc_test", args = {}, data = {} } = {}) {
  const calls = []
  const reply = {
    ok: true,
    as_of: 1797612439,
    data: {
      id: sessionID,
      engine: "opencode",
      role: "standing",
      model: null,
      context_tokens: null,
      context_window: null,
      context_at: null,
      context_target: null,
      ...data,
    },
  }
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
          return Effect.succeed(reply)
        },
      },
    ),
  )
  const result = await Effect.runPromise(tool.execute(args, { sessionID, agent: "mock-agent" }))
  assert.deepEqual(reply, snapshot, "context_status must not mutate Room door response")
  return {
    ...result,
    calls,
    verdict: result.content.split("\n").find((line) => line.startsWith("verdict: ")),
  }
}

test("OpenCode standing seat reads live_context, applies context_target=0.30, uses standing handover wording, and shows failed last_turn_outcome", async () => {
  const res = await runDoor({
    sessionID: "ses_inbox_116",
    data: {
      engine: "opencode",
      role: "standing",
      model: null,
      context_tokens: null,
      context_window: null,
      context_at: null,
      context_target: 0.30,
      live_context: {
        state: "measured",
        source: "opencode_live",
        message_id: "msg_1",
        model: "xai/grok-4.7",
        provider_id: "xai",
        model_id: "grok-4.7",
        tokens: 200000,
        window: 500000,
        window_basis: "limit.context",
        measured_at: 1797612435.503,
        reason: null,
      },
      last_turn_outcome: {
        state: "observed",
        source: "opencode_idle",
        outcome: "failed",
        id: "msg_idle_1",
        at: 1797612436.0,
        error: {
          type: "provider.invalid-request",
          message: "input_too_large: 500010 > 500000",
          status: 400,
          retry_after_ms: null,
        },
        reason: null,
      },
    },
  })

  assert.deepEqual(res.calls, [["bash", ["/fake/scripts/oc.sh", "room", "session", "ses_inbox_116", "--json"]]])
  assert.equal(res.metadata.model, "xai/grok-4.7")
  assert.equal(res.metadata.contextTokens, 200000)
  assert.equal(res.metadata.window, 500000)
  assert.equal(res.metadata.windowSource, "room.session(live_context:limit.context)")
  assert.equal(res.metadata.threshold, 0.30)
  assert.equal(res.metadata.thresholdSource, "room.session(context_target)")
  assert.equal(res.metadata.overThreshold, true)
  assert.match(res.verdict, /^verdict: HANDOFF:/)
  assert.match(res.verdict, /oc\.sh standing hand-over/)
  assert.doesNotMatch(res.verdict, /ConductorState/)
  assert.match(res.content, /last turn outcome: failed \(provider\.invalid-request: input_too_large: 500010 > 500000\) at /)
  assert.equal(res.metadata.lastTurnOutcome?.outcome, "failed")
})

test("OpenCode native window larger than static profile is used verbatim and all seat_roles.toml roles are recognized", async () => {
  // openai/gpt-6.2-sol has static profile window=872000, land_by=0.70; native window=922000 -> 620000/922000=67.2% -> OK!
  const sol = await runDoor({
    data: {
      engine: "opencode",
      role: "worker",
      live_context: {
        state: "measured",
        source: "opencode_live",
        message_id: "msg_sol",
        model: "openai/gpt-6.2-sol",
        provider_id: "openai",
        model_id: "gpt-6.2-sol",
        tokens: 620000,
        window: 922000,
        window_basis: "limit.input",
        measured_at: 1797612435.0,
        reason: null,
      },
    },
  })
  assert.equal(sol.metadata.window, 922000)
  assert.equal(sol.metadata.windowSource, "room.session(live_context:limit.input)")
  assert.equal(sol.metadata.overThreshold, false)
  assert.match(sol.verdict, /^verdict: OK:/)

  for (const role of ["standing", "manager_sub"]) {
    const res = await runDoor({
      data: {
        engine: "opencode",
        role,
        live_context: {
          state: "measured",
          source: "opencode_live",
          message_id: "m",
          model: "xai/grok-4.7",
          provider_id: "xai",
          model_id: "grok-4.7",
          tokens: 460000,
          window: 500000,
          window_basis: "limit.context",
          measured_at: 1797612435.0,
          reason: null,
        },
      },
    })
    assert.match(res.verdict, /^verdict: HANDOFF:/, `role ${role} must classify as HANDOFF`)
  }

  for (const role of ["desk-run", "desk-explain", "desk-grill", "relay-auditor"]) {
    const res = await runDoor({
      data: {
        engine: "opencode",
        role,
        live_context: {
          state: "measured",
          source: "opencode_live",
          message_id: "m",
          model: "xai/grok-4.7",
          provider_id: "xai",
          model_id: "grok-4.7",
          tokens: 460000,
          window: 500000,
          window_basis: "limit.context",
          measured_at: 1797612435.0,
          reason: null,
        },
      },
    })
    assert.match(res.verdict, /^verdict: LAND:/, `role ${role} must classify as LAND`)
  }
})

test("OpenCode missing or not_known live_context degrades honestly to NOT KNOWN and malformed live_context refuses via Tool.Error", async () => {
  // Mixed-version Room (live_context omitted): honest NOT KNOWN without throwing room_door_malformed.
  const mixed = await runDoor({
    data: {
      engine: "opencode",
      role: "standing",
      model: null,
      context_tokens: null,
      context_window: null,
      context_at: null,
    },
  })
  assert.match(mixed.verdict, /^verdict: NOT KNOWN:/)
  assert.ok(mixed.metadata.missing.some((m) => m.includes("live_context not known")))
  assert.equal(mixed.metadata.contextTokens, null)
  assert.equal(mixed.metadata.window, null)

  // live_context.state === "not_known": preserves exact reason, never fabricates 0.
  const notKnown = await runDoor({
    data: {
      engine: "opencode",
      role: "worker",
      live_context: {
        state: "not_known",
        source: "opencode_live",
        message_id: null,
        model: "xai/grok-4.7",
        provider_id: "xai",
        model_id: "grok-4.7",
        tokens: 200000,
        window: null,
        window_basis: null,
        measured_at: 1797612435.0,
        reason: "live GET /api/model omits exact ('xai', 'grok-4.7')",
      },
    },
  })
  assert.match(notKnown.verdict, /^verdict: NOT KNOWN:/)
  assert.ok(notKnown.metadata.missing.some((m) => m.includes("live GET /api/model omits exact")))

  // Malformed live_context fails via Tool.Error("room_door_malformed").
  for (const badLive of ["bad", { state: "bogus" }, { state: "measured", model: "xai/grok-4.7", tokens: "200", window: 500000, measured_at: 100 }]) {
    await assert.rejects(
      () => runDoor({ data: { engine: "opencode", role: "worker", live_context: badLive } }),
      (err) => err._tag === "Tool.Error" && err.metadata?.errorCode === "room_door_malformed",
    )
  }
})
