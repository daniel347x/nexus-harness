// Real plugin setups on one broadcast bus, with adapter-style scoped disposal and immutable owner.json witness.
import assert from "node:assert/strict"
import test from "node:test"
import { copyFile, mkdir, mkdtemp, readFile, readdir, rm, stat, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

const SCRIPTS = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(SCRIPTS, "..")
const EPOCH_SYM = Symbol.for("opencode-companion.stream-native.epoch")
const OBSERVER_SYM = Symbol.for("opencode-companion.stream-native.observer")

async function stageBoundSnapshot(baseDir) {
  const root = join(baseDir, "snapshot")
  await mkdir(join(root, "plugins"), { recursive: true })
  await mkdir(join(root, "config"), { recursive: true })
  for (const dir of ["plugins", "config"]) {
    for (const name of await readdir(join(REPO, dir))) {
      const src = join(REPO, dir, name)
      if ((await stat(src)).isFile()) await copyFile(src, join(root, dir, name))
    }
  }
  await writeFile(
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

async function tapLocationsEventually(check) {
  const until = Date.now() + 5000
  while (Date.now() < until) {
    const result = await check()
    if (result) return result
    await new Promise(resolve => setTimeout(resolve, 5))
  }
  assert.fail("private observer fixture barrier did not arrive")
}

function tapBroadcastBus() {
  const active = new Set(), received = [], closedQueued = [], handoffs = []
  let subscriptions = 0, rpcSequence = 0, rpcRegistrations = 0
  const bus = {
    get active() { return active.size },
    get subscriptions() { return subscriptions },
    get rpcRegistrations() { return rpcRegistrations },
    received, closedQueued, handoffs, beforeHandoff: undefined,
    publish(event) { for (const sub of active) sub.push(event) },
    end() { for (const sub of [...active]) sub.close() },
    async registerRPC(definition, handlers, location) {
      assert.deepEqual(definition.methods, {}, "private drain fence exposes no work-control method")
      assert.deepEqual(handlers, {})
      assert.deepEqual(Object.keys(definition.events), ["handoff"])
      const schema = definition.events.handoff.schema
      assert.equal(schema.type, "object")
      assert.equal(schema.additionalProperties, false)
      assert.deepEqual(schema.required, ["native_epoch", "plugin_generation", "boundary_id"])
      assert.ok(schema.required.every(key => schema.properties[key].type === "string"))
      rpcRegistrations++
      let disposed = false
      return {
        events: { async emit(name, data) {
          assert.equal(disposed, false)
          assert.equal(name, "handoff")
          assert.deepEqual(Object.keys(data).sort(), schema.required.slice().sort())
          assert.ok(Object.values(data).every(value => typeof value === "string" && /^[a-f0-9-]{36}$/.test(value)))
          const marker = { id: `rpc_boundary_${++rpcSequence}`, type: `rpc.${definition.id}.${name}`,
            created: 1001, location, data: structuredClone(data) }
          await bus.beforeHandoff?.(marker)
          handoffs.push(marker)
          bus.publish(marker) // same FIFO volatile broadcast as native facts
        } },
        async dispose() { if (!disposed) { disposed = true; rpcRegistrations-- } },
      }
    },
    subscribe(signal, scoped) {
      subscriptions++
      const queue = [], waiting = []
      const sub = {
        closed: false,
        queuedIDs() { return queue.map(event => event.id) },
        push(event) {
          received.push({ subscription: sub, eventID: event.id })
          if (waiting.length) waiting.shift()({ done: false, value: event }); else queue.push(event)
        },
        close() {
          if (sub.closed) return
          sub.closed = true
          active.delete(sub)
          closedQueued.push(...queue.map(event => event.id))
          queue.length = 0
          while (waiting.length) waiting.shift()({ done: true })
        },
      }
      active.add(sub)
      scoped.add(sub)
      signal.addEventListener("abort", () => sub.close(), { once: true })
      return { [Symbol.asyncIterator]: () => ({
        next() {
          if (sub.closed) return Promise.resolve({ done: true })
          return queue.length ? Promise.resolve({ done: false, value: queue.shift() }) : new Promise(resolve => waiting.push(resolve))
        },
        return() { sub.close(); return Promise.resolve({ done: true }) },
      }) }
    },
  }
  return bus
}

async function tapLocationsFixture(t, { brokenWriter = false } = {}) {
  delete globalThis[EPOCH_SYM]
  delete globalThis[OBSERVER_SYM]
  const home = await mkdtemp(join(process.env.TMPDIR || tmpdir(), "tap-locations-"))
  const snap = await stageBoundSnapshot(home)
  const nativeRoot = join(home, "native")
  if (brokenWriter) await writeFile(nativeRoot, "inert fixture")
  const bus = tapBroadcastBus(), setups = []
  async function rows() {
    const result = []
    try {
      for (const epoch of await readdir(nativeRoot))
        for (const generation of (await readdir(join(nativeRoot, epoch))).filter(n => n.endsWith(".jsonl")).sort()) {
          const text = await readFile(join(nativeRoot, epoch, generation), "utf8")
          for (const line of text.split("\n").slice(0, -1)) result.push(JSON.parse(line))
        }
    } catch { /* only asynchronously incomplete fixture writes */ }
    return result
  }
  async function ownerRecords() {
    const out = {}
    for (const epoch of await readdir(nativeRoot)) {
      const ownerPath = join(nativeRoot, epoch, "owner.json")
      out[epoch] = JSON.parse(await readFile(ownerPath, "utf8"))
    }
    return out
  }
  async function setup(location, { module = Math.random(), failHook = false, source } = {}) {
    const url = source || pathToFileURL(join(snap, "plugins", "openai-usage-tap.ts"))
    const mod = await import(`${url}?locations=${module}`)
    const hooks = [], scoped = new Set(), lookups = []
    const ctx = { location, rpc: { register: (definition, handlers) => bus.registerRPC(definition, handlers, location) }, session: {
      hook: async (name, fn, filter) => {
        if (failHook) throw new Error("synthetic registration failure")
        hooks.push({ name, fn, filter })
      },
      get: async input => { lookups.push(input); return { data: { model: { providerID: "openai" } } } },
    }, event: { subscribe: options => bus.subscribe(options.signal, scoped) } }
    const cleanup = await mod.setupOpenAIUsageTap(ctx, { nativeRoot })
    const result = { hooks, lookups,
      request(sid = "ses_locations") {
        const beforeRPC = bus.rpcRegistrations
        const event = { sessionID: sid, model: { providerID: "openai", id: "test" },
          baseURL: "http://127.0.0.1:4097/openai/v1", headers: { "session-id": "cache-parent" }, agent: "test", kind: "primary" }
        for (const field of ["request", "response", "body"]) Object.defineProperty(event, field, { get() { throw Error("no body access") } })
        assert.equal(hooks[0].fn(event), undefined, "no async callback or observer I/O wait")
        assert.equal(bus.rpcRegistrations, beforeRPC, "model.request does no lifecycle RPC I/O")
        return event.headers
      },
      async dispose() {
        await cleanup()
        for (const sub of scoped) sub.close()
      },
    }
    setups.push(result)
    return result
  }
  t.after(async () => {
    for (const setup of setups) await setup.dispose()
    assert.equal(bus.rpcRegistrations, 0, "setup-scoped private publishers are released")
    if (!brokenWriter) await tapLocationsEventually(async () => (await rows()).some(r => r.type === "observation.generation.retired"))
    delete globalThis[OBSERVER_SYM]
    await rm(home, { recursive: true, force: true })
  })
  return { home, snap, nativeRoot, bus, setup, rows, ownerRecords,
    until: predicate => tapLocationsEventually(async () => { const r = await rows(); return predicate(r) && r }),
  }
}

const A = { directory: "/private/project", workspaceID: "workspace_a", project: { id: "project" } }
const B = { directory: "/private/project", workspaceID: "workspace_b", project: { id: "project" } }
function tapLocationEvent(seq, type, location = B, data = {}) {
  return { id: `evt_locations_${seq}`, type, created: 1000 + seq, location: location && { ...location },
    durable: { aggregateID: "ses_locations", seq },
    data: { sessionID: "ses_locations", assistantMessageID: "msg_locations", ...data } }
}

async function testTapLocationsShareGlobalGeneration(t) {
  const f = await tapLocationsFixture(t)
  const a = await f.setup(A), b = await f.setup(B)
  const ah = a.request(), bh = b.request()
  f.bus.publish(tapLocationEvent(1, "session.step.started", B, { model: { providerID: "openai", id: "test" } }))
  f.bus.publish(tapLocationEvent(2, "session.tool.called", B, { id: "call_locations", input: "SECRET_SENTINEL", state: { itemId: "item_locations", private: "SECRET_SENTINEL" } }))
  const rows = await f.until(rows => rows.some(r => r.event_id === "evt_locations_2"))
  assert.equal(f.bus.subscriptions, 1, "two real plugin setups must not subscribe twice to the same global bus")
  assert.equal(rows.filter(r => r.event_id === "evt_locations_1").length, 1)
  assert.equal(rows.filter(r => r.event_id === "evt_locations_2").length, 1)
  assert.equal(ah["x-oc-observe-plugin-generation"], bh["x-oc-observe-plugin-generation"])
  for (const h of [ah, bh]) {
    assert.equal(h["session-id"], "cache-parent")
    for (const r of rows) {
      assert.equal(h["x-oc-observe-native-epoch"], r.native_epoch)
      assert.equal(h["x-oc-observe-plugin-generation"], r.plugin_generation)
      assert.equal(h["x-oc-observe-plugin-hash"], r.plugin_hash)
    }
    assert.equal(h["x-oc-observe-native-state"], "observing")
  }
  assert.notEqual(ah["x-oc-observe-call-id"], bh["x-oc-observe-call-id"])
  assert.doesNotMatch(JSON.stringify(rows), /SECRET_SENTINEL|\/private\/project|workspace_[ab]/)
  const owners = await f.ownerRecords()
  const owner = owners[ah["x-oc-observe-native-epoch"]]
  assert.equal(owner.schema, 1)
  assert.equal(owner.pid, process.pid)
  assert.ok(Number.isSafeInteger(owner.pid_start) && typeof owner.boot_id === "string" && owner.boot_id.length > 0)
  await b.dispose()
  assert.equal(f.bus.active, 1, "nonowner disposal cannot retire the observer")
  f.bus.publish(tapLocationEvent(3, "session.step.streamed", null))
  await f.until(rows => rows.some(r => r.event_id === "evt_locations_3"))
}
test("two locations/modules receive one global broadcast through one actual native generation", testTapLocationsShareGlobalGeneration)

async function testTapOwnerDisposalTransfersScopedSubscription(t) {
  const f = await tapLocationsFixture(t)
  const a = await f.setup(A), b = await f.setup(B)
  const headers = b.request()
  f.bus.publish(tapLocationEvent(1, "session.step.started", B, { model: { providerID: "openai", id: "test" } }))
  await f.until(rows => rows.some(r => r.event_id === "evt_locations_1"))
  await a.dispose()
  assert.equal(f.bus.active, 1)
  f.bus.publish(tapLocationEvent(3, "session.step.streamed", B))
  const rows = await f.until(rows => rows.some(r => r.event_id === "evt_locations_3"))
  assert.equal(rows.filter(r => r.type === "observation.generation.started").length, 1)
  assert.equal(rows.filter(r => r.type === "observation.generation.retired").length, 0)
  assert.equal(rows.filter(r => r.coverage_code === "native_event_gap").length, 1)
  assert.equal(rows.find(r => r.event_id === "evt_locations_3").plugin_generation, headers["x-oc-observe-plugin-generation"])
  assert.equal(b.request()["x-oc-observe-native-state"], "observing")
}
test("subscriber-owner disposal transfers scoped resources without losing shared step/gap state", testTapOwnerDisposalTransfersScopedSubscription)

async function testTapHandoffRequiresExactPositiveBoundary(t) {
  let release, boundary
  const gate = new Promise(resolve => { release = resolve })
  t.after(() => release())
  const f = await tapLocationsFixture(t)
  const a = await f.setup(A), b = await f.setup(B)
  const header = b.request()
  f.bus.beforeHandoff = async marker => {
    boundary = marker
    f.bus.publish(tapLocationEvent(3, "session.step.streamed", B))
    f.bus.publish({ ...marker, id: "rpc_unrelated_boundary", data: {
      ...marker.data, boundary_id: "00000000-0000-0000-0000-000000000000",
    } })
    await gate
  }
  f.bus.publish(tapLocationEvent(1, "session.step.started", B, { model: { providerID: "openai", id: "test" } }))
  f.bus.publish(tapLocationEvent(2, "session.reasoning.started", B, { state: { itemId: "item_prefix" } }))
  let returned = false
  const disposal = a.dispose().then(() => { returned = true })
  await tapLocationsEventually(() => boundary)
  const before = await f.until(rows => rows.some(r => r.event_id === "evt_locations_3"))
  assert.equal(returned, false)
  assert.equal(f.bus.active, 2, "old scope is retained until its exact own boundary, not a guessed empty turn")
  assert.deepEqual(before.filter(r => r.event_id).map(r => r.event_id), ["evt_locations_1", "evt_locations_2", "evt_locations_3"])
  assert.equal(before.filter(r => r.coverage_code).length, 0, "successor intake cannot create a false sequence gap by overtaking the prefix")
  release()
  await disposal
  f.bus.beforeHandoff = undefined
  assert.equal(f.bus.active, 1)
  assert.equal(f.bus.rpcRegistrations, 1, "only B's setup-scoped publisher remains")
  assert.equal(b.request()["x-oc-observe-plugin-generation"], header["x-oc-observe-plugin-generation"])
  assert.doesNotMatch(JSON.stringify(await f.rows()), /rpc_boundary_|rpc_unrelated_boundary|boundary_id/)
  assert.equal(a.lookups.length, 0)
  assert.equal(b.lookups.length, 0)
}
test("subscriber scope return requires its exact ephemeral FIFO boundary, not an unrelated marker", testTapHandoffRequiresExactPositiveBoundary)

async function testTapModuleReloadReportsActualObserver(t) {
  const f = await tapLocationsFixture(t)
  const reload = join(f.snap, "plugins", "reload.ts")
  const tapSource = await readFile(join(f.snap, "plugins", "openai-usage-tap.ts"), "utf8")
  await writeFile(reload, tapSource + "\n// private changed-module hash fixture\n")
  const source = pathToFileURL(reload)
  const a = await f.setup(A, { module: "old" }), b = await f.setup(B, { module: "new", source })
  const old = a.request()
  await a.dispose()
  assert.equal(b.request()["x-oc-observe-plugin-generation"], old["x-oc-observe-plugin-generation"])
  assert.equal(b.request()["x-oc-observe-plugin-hash"], old["x-oc-observe-plugin-hash"], "metadata names the still-active observer, not the newer attaching module")
  await assert.rejects(f.setup(A, { failHook: true }), /model.request registration failed/)
  assert.equal(f.bus.active, 1, "failed registration releases only its own attachment")
  await b.dispose()
  await f.until(rows => rows.some(r => r.type === "observation.generation.retired"))
  assert.equal(f.bus.active, 0)
  const c = await f.setup(B, { module: "fresh", source })
  const current = c.request()
  assert.notEqual(current["x-oc-observe-plugin-generation"], old["x-oc-observe-plugin-generation"])
  assert.notEqual(current["x-oc-observe-plugin-hash"], old["x-oc-observe-plugin-hash"])
  assert.equal(current["x-oc-observe-native-epoch"], old["x-oc-observe-native-epoch"])
  c.request("ses_locations")
  f.bus.publish(tapLocationEvent(1, "session.execution.interrupted", null, { reason: "user", error: "SECRET_SENTINEL" }))
  const rows = await f.until(rows => rows.some(r => r.event_id === "evt_locations_1"))
  assert.equal(rows.find(r => r.event_id === "evt_locations_1").plugin_generation, current["x-oc-observe-plugin-generation"])
  assert.doesNotMatch(JSON.stringify(rows), /SECRET_SENTINEL/)
}
test("module reload shares the actual observer; final release alone starts a fresh generation next time", testTapModuleReloadReportsActualObserver)

async function testTapSharedSubscriberFailure(t) {
  const f = await tapLocationsFixture(t)
  const a = await f.setup(A), b = await f.setup(B)
  f.bus.end()
  await f.until(rows => rows.some(r => r.coverage_code === "native_subscriber_ended"))
  assert.equal(a.request()["x-oc-observe-native-state"], "subscriber_error")
  assert.equal(b.request()["x-oc-observe-native-state"], "subscriber_error")
}
test("subscriber failure is shared truthfully in next-call metadata, never healthy emptiness", testTapSharedSubscriberFailure)

async function testTapSharedWriterFailure(t) {
  const errors = [], original = console.error
  console.error = text => errors.push(JSON.parse(text))
  t.after(() => { console.error = original })
  const f = await tapLocationsFixture(t, { brokenWriter: true })
  const a = await f.setup(A), b = await f.setup(B)
  await tapLocationsEventually(() => errors.length)
  assert.equal(a.request()["x-oc-observe-native-state"], "writer_error")
  assert.equal(b.request()["x-oc-observe-native-state"], "writer_error")
  assert.equal(errors.length, 1)
  assert.deepEqual(Object.keys(errors[0]).sort(), ["coverage_code", "error", "native_epoch", "observed_at_ms", "plugin_generation", "schema", "source"])
}
test("writer failure stays content-free and is the actual shared next-call state", testTapSharedWriterFailure)
