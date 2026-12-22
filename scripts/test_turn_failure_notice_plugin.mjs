// Failing-first Effect-native plugin tests for plugins/turn-failure-notice.ts ([ap:OTCZEW] rev 4 · [ap:6H8PMU] §6.3 #6).
// Runs strictly in tmpdir with zero live OpenCode server, model calls, or live SQLite writes.
import assert from "node:assert/strict"
import test from "node:test"
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs"
import { registerHooks } from "node:module"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

const SCRIPTS = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(SCRIPTS, "..")
const OBSERVER_SYM = Symbol.for("opencode-companion.turn-failure-notice.observer")

// Minimal test-only Effect 4 + Cause/Exit/Stream/Fiber/Location-Context runtime harness (shadows no repository module).
const effectSource = `
export class FiberInterrupted extends Error {
  constructor() { super("interrupted"); this.name = "FiberInterrupted" }
}
class CauseError extends Error {
  constructor(cause) {
    super(cause?.message ?? "cause")
    this._isCauseError = true
    this.cause = cause
  }
}
export const Cause = {
  fail: (error) => ({ _tag: "Fail", error }),
  die: (defect) => ({ _tag: "Die", defect }),
  interrupt: () => ({ _tag: "Interrupt" }),
  hasInterruptsOnly: (cause) => cause?._tag === "Interrupt",
  squash: (cause) => {
    if (!cause) return undefined
    if (cause._tag === "Fail") return cause.error
    if (cause._tag === "Die") return cause.defect
    if (cause._tag === "Interrupt") return new FiberInterrupted()
    return cause
  },
  pretty: (cause) => {
    const sq = Cause.squash(cause)
    return sq instanceof Error ? sq.message : String(sq)
  },
}
export const Exit = {
  succeed: (value) => ({ _tag: "Success", value }),
  fail: (cause) => ({ _tag: "Failure", cause }),
  isSuccess: (exit) => exit?._tag === "Success",
  isFailure: (exit) => exit?._tag === "Failure",
}
function toCause(err, rt) {
  if (err?._isCauseError) return err.cause
  if (err instanceof FiberInterrupted || (rt?.signal?.aborted && !rt?.uninterruptible)) return Cause.interrupt()
  return Cause.fail(err)
}
function defaultContext() {
  return { location: null, loggers: [] }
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
  failCause: (cause) => make(() => Promise.reject(Cause.hasInterruptsOnly(cause) ? new FiberInterrupted() : new CauseError(cause))),
  promise: (fn) => make(() => Promise.resolve().then(fn)),
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) =>
    Promise.resolve().then(() => fn(rt.signal)).catch((e) => Promise.reject(onErr ? onErr(e) : e)),
  ),
  context: () => make((rt) => Promise.resolve(rt.context ?? defaultContext())),
  updateContext: (fn) => (eff) => make((rt) => eff.run({ ...rt, context: fn(rt.context ?? defaultContext()) })),
  logError: (msg, extra) => make((rt) => {
    const line = extra !== undefined ? \`\${msg} \${JSON.stringify(extra)}\` : String(msg)
    rt.context?.loggers?.push(line)
    return Promise.resolve(undefined)
  }),
  map: (fn) => (eff) => make(async (rt) => fn(await eff.run(rt))),
  flatMap: (fn) => (eff) => make(async (rt) => (await fn(await eff.run(rt))).run(rt)),
  catch: (fn) => (eff) => make(async (rt) => {
    try { return await eff.run(rt) } catch (err) {
      if (err instanceof FiberInterrupted || (rt.signal?.aborted && !rt.uninterruptible)) throw err
      const rec = fn(err)
      return rec && rec._eff ? await rec.run(rt) : rec
    }
  }),
  catchCause: (fn) => (eff) => make(async (rt) => {
    try { return await eff.run(rt) } catch (err) {
      const cause = toCause(err, rt)
      const rec = fn(cause)
      return rec && rec._eff ? await rec.run(rt) : rec
    }
  }),
  onExit: (fn) => (eff) => make(async (rt) => {
    try {
      const val = await eff.run(rt)
      const cleanup = fn(Exit.succeed(val))
      if (cleanup && cleanup._eff) await cleanup.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })
      return val
    } catch (err) {
      const cause = toCause(err, rt)
      const cleanup = fn(Exit.fail(cause))
      if (cleanup && cleanup._eff) await cleanup.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })
      throw err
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
  addFinalizer: (fn) => make(async (rt) => {
    rt.finalizers.push((closeCtx) => fn().run({
      ...rt,
      context: closeCtx ?? rt.context ?? defaultContext(),
      signal: new AbortController().signal,
      finalizers: [],
      uninterruptible: true,
    }))
  }),
  acquireRelease: (acquire, release) => make(async (rt) => {
    const resource = await acquire.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })
    rt.finalizers.push((closeCtx) => release(resource).run({
      ...rt,
      context: closeCtx ?? rt.context ?? defaultContext(),
      signal: new AbortController().signal,
      finalizers: [],
      uninterruptible: true,
    }))
    return resource
  }),
  forkScoped: (effOrOpts) => {
    const forkEff = (eff) => make(async (rt) => {
      const controller = new AbortController()
      const childFinalizers = []
      const inheritedCtx = rt.context ?? defaultContext()
      const promise = eff.run({ signal: controller.signal, finalizers: childFinalizers, context: inheritedCtx }).catch((err) => {
        if (err instanceof FiberInterrupted) return undefined
        throw err
      })
      const fiber = {
        _fiber: true,
        controller,
        promise,
        async interrupt() {
          controller.abort()
          try { await promise } catch {}
          for (let i = childFinalizers.length - 1; i >= 0; i--) await childFinalizers[i]()
        },
      }
      rt.finalizers.push(() => fiber.interrupt())
      return fiber
    })
    return effOrOpts && effOrOpts._eff ? forkEff(effOrOpts) : forkEff
  },
  forkDetach: (eff) => make(async (rt) => {
    const controller = new AbortController()
    const childFinalizers = []
    const inheritedCtx = rt.context ?? defaultContext()
    const promise = eff.run({ signal: controller.signal, finalizers: childFinalizers, context: inheritedCtx }).catch((err) => {
      if (err instanceof FiberInterrupted) return undefined
      throw err
    })
    return {
      _fiber: true,
      controller,
      promise,
      async interrupt() {
        controller.abort()
        try { await promise } catch {}
        for (let i = childFinalizers.length - 1; i >= 0; i--) await childFinalizers[i]()
      },
    }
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
  runPromise: (eff, opts = {}) => eff.run({
    signal: opts.signal ?? new AbortController().signal,
    finalizers: [],
    context: opts.context ?? defaultContext(),
  }),
}

export const Fiber = {
  interrupt: (fiber) => make(async () => { if (fiber && fiber.interrupt) await fiber.interrupt() }),
}

export const Stream = {
  runForEach: (fn) => (stream) => make(async (rt) => {
    const iter = stream._makeIterator ? stream._makeIterator(rt.signal, rt.context) : stream[Symbol.asyncIterator]()
    const onAbort = () => { void iter.return?.() }
    rt.signal?.addEventListener("abort", onAbort, { once: true })
    try {
      while (!rt.signal?.aborted) {
        const next = await iter.next()
        if (next.done) break
        if (rt.signal?.aborted) break
        const eff = fn(next.value)
        if (eff && eff._eff) await eff.run(rt)
      }
    } finally {
      rt.signal?.removeEventListener("abort", onAbort)
      await iter.return?.()
    }
  }),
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

function stageSnapshot(baseDir) {
  const root = join(baseDir, "snapshot")
  mkdirSync(join(root, "plugins"), { recursive: true })
  mkdirSync(join(root, "config"), { recursive: true })
  for (const dir of ["plugins", "config"]) {
    for (const name of readdirSync(join(REPO, dir))) {
      const src = join(REPO, dir, name)
      if (statSync(src).isFile()) copyFileSync(src, join(root, dir, name))
    }
  }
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
  )
  return root
}

function makeBroadcastBus() {
  const subs = new Set()
  const subscribeCalls = []
  return {
    subscribeCalls,
    get activeCount() { return subs.size },
    get activeAmbientLocations() { return [...subs].map((s) => s.ambientLocation) },
    publish(event) {
      for (const sub of [...subs]) {
        if (sub.types && !sub.types.includes(event.type)) continue
        // Model OpenCode Bus.local() (packages/core/src/bus.ts:745-763):
        // when Location.Service is present in fiber context, drop events from other Locations.
        if (sub.ambientLocation !== null && event.location && event.location !== sub.ambientLocation) continue
        sub.push(event)
      }
    },
    closeAll() {
      for (const sub of [...subs]) sub.close()
    },
    failAll(err) {
      for (const sub of [...subs]) sub.fail(err)
    },
    makeContext() {
      return {
        event: {
          subscribe(input) {
            subscribeCalls.push(input)
            return {
              _makeIterator(signal, context) {
                const queue = []
                const waiting = []
                const sub = {
                  types: input?.types ?? null,
                  ambientLocation: context?.location ?? null,
                  closed: false,
                  failure: null,
                  push(ev) {
                    if (sub.closed) return
                    if (waiting.length) waiting.shift().resolve({ done: false, value: ev })
                    else queue.push(ev)
                  },
                  fail(err) {
                    if (sub.closed) return
                    sub.closed = true
                    sub.failure = err
                    subs.delete(sub)
                    while (waiting.length) waiting.shift().reject(err)
                  },
                  close() {
                    if (sub.closed) return
                    sub.closed = true
                    subs.delete(sub)
                    while (waiting.length) waiting.shift().resolve({ done: true, value: undefined })
                  },
                }
                subs.add(sub)
                signal?.addEventListener("abort", () => sub.close(), { once: true })
                return {
                  next() {
                    if (queue.length) return Promise.resolve({ done: false, value: queue.shift() })
                    if (sub.failure) return Promise.reject(sub.failure)
                    if (sub.closed) return Promise.resolve({ done: true, value: undefined })
                    return new Promise((resolve, reject) => waiting.push({ resolve, reject }))
                  },
                  return() {
                    sub.close()
                    return Promise.resolve({ done: true, value: undefined })
                  },
                }
              },
            }
          },
        },
      }
    },
  }
}

async function waitFor(pred, timeoutMs = 3000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (pred()) return
    await new Promise((r) => setTimeout(r, 10))
  }
  assert.fail("timed out waiting for plugin observer condition")
}

async function mountScoped(effectFn, { loadContext, closeContext } = {}) {
  const finalizers = []
  const rt = {
    signal: new AbortController().signal,
    finalizers,
    context: loadContext ?? { location: null, loggers: [] },
  }
  await effectFn.run(rt)
  return async () => {
    for (let i = finalizers.length - 1; i >= 0; i--) {
      await finalizers[i](closeContext ?? rt.context)
    }
  }
}

test("singleton two-location mount fires once for session.execution.failed with clean O21 env, ignores interrupt/retry, handles transfer and errors", async (t) => {
  const tmp = mkdtempSync(join(tmpdir(), "turn-failure-plugin-"))
  t.after(() => {
    delete globalThis[OBSERVER_SYM]
    rmSync(tmp, { recursive: true, force: true })
  })
  const snap = stageSnapshot(tmp)
  const modUrl = pathToFileURL(join(snap, "plugins", "turn-failure-notice.ts")).href
  const { Effect } = await import("effect")
  const { default: TurnFailureNoticePlugin, effectTurnFailureNotice } = await import(modUrl)

  assert.equal(TurnFailureNoticePlugin.id, "opencode-companion.turn-failure-notice")
  assert.equal(typeof TurnFailureNoticePlugin.effect, "function")

  const bus = makeBroadcastBus()
  const calls = []
  const loggedErrors = []
  let failNext = false
  const fakeRun = (cmd, args, payload, env) =>
    Effect.sync(() => {
      calls.push({ cmd, args, payload, env })
      if (failNext) {
        failNext = false
        throw new Error("synthetic bridge error")
      }
      return { ok: true, data: { emitted: true } }
    })

  const dirtyBaseEnv = {
    PATH: process.env.PATH,
    CC_CONTEXT_EXECUTION_ID: "cc-ambient",
    CC_CONTEXT_GENERATION: "3",
    CC_CONTEXT_BINDING: "secret-cc",
    AGY_CONTEXT_EXECUTION_ID: "agy-ambient",
    AGY_CONTEXT_GENERATION: "2",
    AGY_CONTEXT_BINDING: "secret-agy",
    OPENCODE_SESSION_ID: "ses_stale_ambient",
  }

  const opts = {
    run: fakeRun,
    baseEnv: dirtyBaseEnv,
    logError: (msg) => loggedErrors.push(msg),
  }

  // Mount twice (simulating 2 OpenCode locations in one process).
  const disposeLoc1 = await mountScoped(effectTurnFailureNotice(bus.makeContext(), opts))
  const disposeLoc2 = await mountScoped(effectTurnFailureNotice(bus.makeContext(), opts))

  assert.equal(bus.subscribeCalls.length, 1, "process singleton must subscribe once across 2 locations")
  assert.deepEqual(bus.subscribeCalls[0], { types: ["session.execution.failed"] })
  assert.equal(bus.activeCount, 1)

  // Emit failed, interrupted, retry, succeeded, duplicate failed, and malformed events.
  bus.publish({
    id: "evt_fail_001",
    type: "session.execution.failed",
    created: 1700001000000,
    durable: { aggregateID: "ses_target_1", seq: 7 },
    data: {
      sessionID: "ses_target_1",
      error: { type: "provider.invalid-request", message: "input_too_large", status: 400 },
    },
  })
  bus.publish({
    id: "evt_int_001",
    type: "session.execution.interrupted",
    created: 1700001001000,
    data: { sessionID: "ses_target_1", reason: "user" },
  })
  bus.publish({
    id: "evt_retry_001",
    type: "session.retry.scheduled",
    created: 1700001002000,
    data: { sessionID: "ses_target_1", assistantMessageID: "msg_1", attempt: 1, at: 1700001005000 },
  })
  bus.publish({
    id: "evt_ok_001",
    type: "session.execution.succeeded",
    created: 1700001003000,
    data: { sessionID: "ses_target_1" },
  })
  // Exact duplicate event_id must be deduped locally.
  bus.publish({
    id: "evt_fail_001",
    type: "session.execution.failed",
    created: 1700001000000,
    data: {
      sessionID: "ses_target_1",
      error: { type: "provider.invalid-request", message: "input_too_large", status: 400 },
    },
  })
  // Invalid event id (missing evt_) must be ignored.
  bus.publish({
    id: "bad_event_id",
    type: "session.execution.failed",
    created: 1700001004000,
    data: { sessionID: "ses_target_1", error: { type: "x", message: "y" } },
  })

  await waitFor(() => calls.length === 1)
  await new Promise((r) => setTimeout(r, 40))
  assert.equal(calls.length, 1, "only one bridge call must fire for session.execution.failed")

  const call = calls[0]
  assert.equal(call.cmd, "bash")
  assert.equal(call.args[1], "room")
  assert.equal(call.args[2], "report-turn-failure")
  assert.equal(call.args[3], "--json")
  assert.equal(call.args[0].endsWith("scripts/oc.sh"), true)
  assert.deepEqual(call.payload, {
    session_id: "ses_target_1",
    event_id: "evt_fail_001",
    created_ms: 1700001000000,
    error: {
      type: "provider.invalid-request",
      message: "input_too_large",
      status: 400,
      retry_after_ms: null,
    },
  })
  // Verify O21 clean single-identity child env (zero CC_*/AGY_* leakage).
  assert.equal(call.env.OPENCODE_SESSION_ID, "ses_target_1")
  assert.equal(call.env.CC_CONTEXT_EXECUTION_ID, undefined)
  assert.equal(call.env.CC_CONTEXT_GENERATION, undefined)
  assert.equal(call.env.CC_CONTEXT_BINDING, undefined)
  assert.equal(call.env.AGY_CONTEXT_EXECUTION_ID, undefined)
  assert.equal(call.env.AGY_CONTEXT_GENERATION, undefined)
  assert.equal(call.env.AGY_CONTEXT_BINDING, undefined)

  // Unload location 1 while location 2 remains active -> observer hands off cleanly to location 2.
  await disposeLoc1()
  assert.equal(bus.activeCount, 1, "surviving location 2 must take over the single subscription")

  // Bridge error logs visibly and does not kill the observer stream.
  failNext = true
  bus.publish({
    id: "evt_fail_002",
    type: "session.execution.failed",
    created: 1700001005000,
    data: {
      sessionID: "ses_target_2",
      error: { type: "provider.timeout", message: "timed out", retryAfterMs: 5000 },
    },
  })
  await waitFor(() => loggedErrors.length === 1)
  assert.match(loggedErrors[0], /synthetic bridge error/)

  // Subsequent event after bridge error still delivers!
  bus.publish({
    id: "evt_fail_003",
    type: "session.execution.failed",
    created: 1700001006000,
    data: {
      sessionID: "ses_target_3",
      error: { type: "provider.rate-limit", message: "429", status: 429, retryAfterMs: 12000 },
    },
  })
  await waitFor(() => calls.length === 3)
  assert.equal(calls[2].payload.event_id, "evt_fail_003")
  assert.equal(calls[2].payload.error.retry_after_ms, 12000)

  // Unload location 2 (final location) -> clean teardown and singleton released.
  await disposeLoc2()
  assert.equal(bus.activeCount, 0)
  assert.equal(globalThis[OBSERVER_SYM], undefined)
})

test("local FIFO dedup stays bounded at 256 event IDs", async (t) => {
  const tmp = mkdtempSync(join(tmpdir(), "turn-failure-fifo-"))
  t.after(() => {
    delete globalThis[OBSERVER_SYM]
    rmSync(tmp, { recursive: true, force: true })
  })
  const snap = stageSnapshot(tmp)
  const modUrl = pathToFileURL(join(snap, "plugins", "turn-failure-notice.ts")).href
  const { Effect } = await import("effect")
  const { effectTurnFailureNotice } = await import(modUrl)

  const bus = makeBroadcastBus()
  const seen = []
  const dispose = await mountScoped(
    effectTurnFailureNotice(bus.makeContext(), {
      run: (_cmd, _args, payload) => Effect.sync(() => { seen.push(payload.event_id); return { ok: true } }),
      baseEnv: { PATH: process.env.PATH },
    }),
  )
  for (let i = 0; i < 257; i++) {
    bus.publish({
      id: `evt_fifo_${i}`,
      type: "session.execution.failed",
      created: 1700002000000 + i,
      data: { sessionID: "ses_fifo_1", error: { type: "provider.error", message: `e${i}` } },
    })
  }
  await waitFor(() => seen.length === 257)
  // evt_fifo_256 is still inside the 256-entry window -> deduped; evt_fifo_0 was evicted -> admitted again.
  bus.publish({
    id: "evt_fifo_256",
    type: "session.execution.failed",
    created: 1700002001000,
    data: { sessionID: "ses_fifo_1", error: { type: "provider.error", message: "dup" } },
  })
  bus.publish({
    id: "evt_fifo_0",
    type: "session.execution.failed",
    created: 1700002001001,
    data: { sessionID: "ses_fifo_1", error: { type: "provider.error", message: "evicted" } },
  })
  await waitFor(() => seen.length === 258)
  assert.equal(seen[257], "evt_fifo_0")
  await dispose()
})

test("Scope.close handoff restores Plugin.load context so Bus.local delivers events from other locations ([ap:3DT500])", async (t) => {
  const tmp = mkdtempSync(join(tmpdir(), "turn-failure-handoff-"))
  t.after(() => {
    delete globalThis[OBSERVER_SYM]
    rmSync(tmp, { recursive: true, force: true })
  })
  const snap = stageSnapshot(tmp)
  const modUrl = pathToFileURL(join(snap, "plugins", "turn-failure-notice.ts")).href
  const { Effect } = await import("effect")
  const mod = await import(modUrl)
  const { effectTurnFailureNotice } = mod

  const bus = makeBroadcastBus()
  const calls = []
  const loggers = []
  const loadContext = { location: null, loggers }
  const opts = {
    run: (_cmd, _args, payload) => Effect.sync(() => { calls.push(payload); return { ok: true } }),
    baseEnv: { PATH: process.env.PATH },
  }

  // Mount locA and locB inside clean Plugin.load context (ambient Location stripped),
  // but run Scope.close finalizers carrying each closing Location's @opencode/Location.
  const disposeLocA = await mountScoped(effectTurnFailureNotice(bus.makeContext(), opts), {
    loadContext,
    closeContext: { location: "locA", loggers },
  })
  const disposeLocB = await mountScoped(effectTurnFailureNotice(bus.makeContext(), opts), {
    loadContext,
    closeContext: { location: "locB", loggers },
  })

  // Unload locA: Scope.close runs detach() with ambientLocation = "locA".
  // Without restoring entry.loadContext, Bus.local() filters the handed-off stream to locA and drops locB events!
  await disposeLocA()
  assert.equal(bus.activeCount, 1)
  assert.deepEqual(bus.activeAmbientLocations, [null], "handed-off stream must restore loadContext with Location.Service absent")

  bus.publish({
    id: "evt_after_handoff_locB",
    type: "session.execution.failed",
    created: 1700003000000,
    location: "locB",
    data: { sessionID: "ses_locB_1", error: { type: "provider.invalid-request", message: "boom", status: 400 } },
  })
  await waitFor(() => calls.length === 1)
  assert.equal(calls[0].event_id, "evt_after_handoff_locB")
  assert.equal(calls[0].session_id, "ses_locB_1")

  assert.equal(typeof mod.getTurnFailureObserverStatus, "function")
  const st = mod.getTurnFailureObserverStatus()
  assert.deepEqual(Object.keys(st).sort(), ["last_error", "owner_count", "plugin_dir", "state"])
  assert.equal(st.state, "observing")
  assert.equal(st.owner_count, 1)
  assert.equal(st.last_error, null)
  assert.equal(st.plugin_dir, join(resolve(snap), "plugins"))

  await disposeLocB()
  assert.equal(mod.getTurnFailureObserverStatus(), null)
})

test("overlapping pluginDir reload installs fresh observer, retires old fiber, and ignores old detach ([ap:3DT500])", async (t) => {
  const tmp = mkdtempSync(join(tmpdir(), "turn-failure-takeover-"))
  t.after(() => {
    delete globalThis[OBSERVER_SYM]
    rmSync(tmp, { recursive: true, force: true })
  })
  const snap = stageSnapshot(tmp)
  const modUrl = pathToFileURL(join(snap, "plugins", "turn-failure-notice.ts")).href
  const { Effect } = await import("effect")
  const mod = await import(modUrl)
  const { effectTurnFailureNotice } = mod

  const bus = makeBroadcastBus()
  const callsA = []
  const callsB = []
  const loadContext = { location: null, loggers: [] }

  const disposeSnapA = await mountScoped(
    effectTurnFailureNotice(bus.makeContext(), {
      pluginDir: "/snapshots/snapA/plugins",
      run: (_cmd, _args, payload) => Effect.sync(() => { callsA.push(payload); return { ok: true } }),
      baseEnv: { PATH: process.env.PATH },
    }),
    { loadContext, closeContext: { location: "locA", loggers: [] } },
  )
  const oldObserver = globalThis[OBSERVER_SYM]
  assert.equal(bus.activeCount, 1)

  // New snapshot attaches while snapA is still held -> must supersede globalState[OBSERVER_KEY] and retire oldObserver.
  const disposeSnapB = await mountScoped(
    effectTurnFailureNotice(bus.makeContext(), {
      pluginDir: "/snapshots/snapB/plugins",
      run: (_cmd, _args, payload) => Effect.sync(() => { callsB.push(payload); return { ok: true } }),
      baseEnv: { PATH: process.env.PATH },
    }),
    { loadContext, closeContext: { location: "locB", loggers: [] } },
  )

  assert.notEqual(globalThis[OBSERVER_SYM], oldObserver, "new pluginDir must install a fresh observer")
  assert.equal(oldObserver.retired, true, "superseded observer must be retired")
  assert.equal(oldObserver.status().state, "retired")
  assert.equal(bus.activeCount, 1, "superseded observer fiber must be interrupted")
  assert.equal(typeof mod.getTurnFailureObserverStatus, "function")
  assert.deepEqual(mod.getTurnFailureObserverStatus(), {
    state: "observing",
    plugin_dir: "/snapshots/snapB/plugins",
    owner_count: 1,
    last_error: null,
  })

  // Unloading held snapA must be a no-op that never clears snapB's global observer or disrupts its feed.
  await disposeSnapA()
  assert.equal(bus.activeCount, 1)
  assert.equal(mod.getTurnFailureObserverStatus().plugin_dir, "/snapshots/snapB/plugins")

  bus.publish({
    id: "evt_takeover_1",
    type: "session.execution.failed",
    created: 1700004000000,
    location: "locC",
    data: { sessionID: "ses_takeover_1", error: { type: "provider.error", message: "after takeover" } },
  })
  await waitFor(() => callsB.length === 1)
  assert.equal(callsA.length, 0, "retired snapA closure must not handle events after takeover")
  assert.equal(callsB[0].event_id, "evt_takeover_1")

  await disposeSnapB()
  assert.equal(bus.activeCount, 0)
  assert.equal(globalThis[OBSERVER_SYM], undefined)
  assert.equal(mod.getTurnFailureObserverStatus(), null)
})

test("stream EOF/error transitions observer out of observing and bridge error logs via Effect.logError ([ap:3DT500])", async (t) => {
  const tmp = mkdtempSync(join(tmpdir(), "turn-failure-status-"))
  t.after(() => {
    delete globalThis[OBSERVER_SYM]
    rmSync(tmp, { recursive: true, force: true })
  })
  const snap = stageSnapshot(tmp)
  const modUrl = pathToFileURL(join(snap, "plugins", "turn-failure-notice.ts")).href
  const { Effect } = await import("effect")
  const mod = await import(modUrl)
  const { effectTurnFailureNotice } = mod
  assert.equal(typeof mod.getTurnFailureObserverStatus, "function")

  // 1. Bridge error without options.logError logs via Effect.logError, sets last_error (kind='bridge'), stays observing, and delivers next event.
  const bus1 = makeBroadcastBus()
  const loggers1 = []
  const calls1 = []
  let failOnce = true
  const dispose1 = await mountScoped(
    effectTurnFailureNotice(bus1.makeContext(), {
      pluginDir: "/snapshots/status1/plugins",
      run: (_cmd, _args, payload) =>
        Effect.sync(() => {
          calls1.push(payload.event_id)
          if (failOnce) {
            failOnce = false
            throw new Error("bridge exploded")
          }
          return { ok: true }
        }),
      baseEnv: { PATH: process.env.PATH },
    }),
    { loadContext: { location: null, loggers: loggers1 } },
  )
  bus1.publish({
    id: "evt_bridge_err_1",
    type: "session.execution.failed",
    created: 1700005000000,
    data: { sessionID: "ses_b1", error: { type: "provider.timeout", message: "t1" } },
  })
  await waitFor(() => loggers1.length === 1)
  assert.match(loggers1[0], /bridge exploded/)
  const stAfterBridgeErr = mod.getTurnFailureObserverStatus()
  assert.equal(stAfterBridgeErr.state, "observing")
  assert.equal(stAfterBridgeErr.last_error.kind, "bridge")
  assert.match(stAfterBridgeErr.last_error.message, /bridge exploded/)
  assert.equal(typeof stAfterBridgeErr.last_error.at_ms, "number")

  bus1.publish({
    id: "evt_bridge_ok_2",
    type: "session.execution.failed",
    created: 1700005001000,
    data: { sessionID: "ses_b2", error: { type: "provider.timeout", message: "t2" } },
  })
  await waitFor(() => calls1.length === 2)
  assert.equal(calls1[1], "evt_bridge_ok_2")

  // 2. Unexpected normal stream EOF transitions state to "stream_ended" (never lying "observing").
  bus1.closeAll()
  await waitFor(() => mod.getTurnFailureObserverStatus()?.state === "stream_ended")
  assert.equal(mod.getTurnFailureObserverStatus().state, "stream_ended")
  await dispose1()
  assert.equal(mod.getTurnFailureObserverStatus(), null)

  // 3. Stream error transitions state to "stream_error", records last_error (kind='stream'), and logs via Effect.logError.
  const bus2 = makeBroadcastBus()
  const loggers2 = []
  const dispose2 = await mountScoped(
    effectTurnFailureNotice(bus2.makeContext(), {
      pluginDir: "/snapshots/status2/plugins",
      run: () => Effect.succeed({ ok: true }),
      baseEnv: { PATH: process.env.PATH },
    }),
    { loadContext: { location: null, loggers: loggers2 } },
  )
  bus2.failAll(new Error("pubsub died"))
  await waitFor(() => mod.getTurnFailureObserverStatus()?.state === "stream_error")
  const stStreamErr = mod.getTurnFailureObserverStatus()
  assert.equal(stStreamErr.state, "stream_error")
  assert.equal(stStreamErr.last_error.kind, "stream")
  assert.match(stStreamErr.last_error.message, /pubsub died/)
  assert.equal(typeof stStreamErr.last_error.at_ms, "number")
  assert.ok(loggers2.some((line) => /pubsub died/.test(line)), "stream error must log via Effect.logError")
  await dispose2()
})
