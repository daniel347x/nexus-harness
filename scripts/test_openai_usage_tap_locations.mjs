// H1: real plugin setups on one broadcast bus, with adapter-style scoped disposal.
import assert from "node:assert/strict"
import test from "node:test"
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises"
import { join } from "node:path"
import { pathToFileURL } from "node:url"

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
  const active = new Set()
  let subscriptions = 0
  return {
    get active() { return active.size },
    get subscriptions() { return subscriptions },
    publish(event) { for (const sub of active) sub.push(event) },
    end() { for (const sub of [...active]) sub.close() },
    subscribe(signal, scoped) {
      subscriptions++
      const queue = [], waiting = []
      const sub = {
        closed: false,
        push(event) { if (waiting.length) waiting.shift()({ done: false, value: event }); else queue.push(event) },
        close() {
          if (sub.closed) return
          sub.closed = true
          active.delete(sub)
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
}

async function tapLocationsFixture(t, { brokenWriter = false } = {}) {
  const home = await mkdtemp(join(process.env.TMPDIR || "/tmp/opencode", "tap-locations-"))
  process.env.OC_STREAM_NATIVE_ROOT = join(home, "native")
  process.env.OPENCODE_PROBE_PROXY_URL = "http://127.0.0.1:49991"
  if (brokenWriter) await writeFile(process.env.OC_STREAM_NATIVE_ROOT, "inert fixture")
  const bus = tapBroadcastBus(), setups = []
  async function rows() {
    const result = []
    try {
      for (const epoch of await readdir(join(home, "native")))
        for (const generation of await readdir(join(home, "native", epoch))) {
          const text = await readFile(join(home, "native", epoch, generation), "utf8")
          for (const line of text.split("\n").slice(0, -1)) result.push(JSON.parse(line))
        }
    } catch { /* only asynchronously incomplete fixture writes */ }
    return result
  }
  async function setup(location, { module = Math.random(), get, failHook = false, source } = {}) {
    const url = source || new URL("../plugins/openai-usage-tap.ts", import.meta.url)
    const { default: Plugin } = await import(`${url}?locations=${module}`)
    const hooks = [], scoped = new Set(), lookups = []
    const ctx = { location, session: {
      hook: async (name, fn, filter) => {
        if (failHook) throw new Error("synthetic registration failure")
        hooks.push({ name, fn, filter })
      },
      get: async input => { lookups.push(input); return get ? get(input) : { data: { model: { providerID: "openai" } } } },
    }, event: { subscribe: options => bus.subscribe(options.signal, scoped) } }
    const cleanup = await Plugin.setup(ctx)
    const result = { hooks, lookups,
      request(sid = "ses_locations") {
        const event = { sessionID: sid, model: { providerID: "openai", id: "test" },
          baseURL: "http://127.0.0.1:49991/openai/v1", headers: { "session-id": "cache-parent" }, agent: "test", kind: "primary" }
        for (const field of ["request", "response", "body"]) Object.defineProperty(event, field, { get() { throw Error("no body access") } })
        assert.equal(hooks[0].fn(event), undefined, "no async callback or observer I/O wait")
        return event.headers
      },
      async dispose() {
        await cleanup()
        // Actual Promise adapter closes every iterator created by this setup
        // after its cleanup; a singleton cannot keep this old scoped iterator.
        for (const sub of scoped) sub.close()
      },
    }
    setups.push(result)
    return result
  }
  t.after(async () => {
    for (const setup of setups) await setup.dispose()
    if (!brokenWriter) await tapLocationsEventually(async () => (await rows()).some(r => r.type === "observation.generation.retired"))
    await rm(home, { recursive: true, force: true })
  })
  return { home, bus, setup, rows,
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
  await b.dispose()
  assert.equal(f.bus.active, 1, "nonowner disposal cannot retire the observer")
  f.bus.publish(tapLocationEvent(3, "session.step.streamed", null)) // optional location stays observable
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

async function testTapHandoffPreservesAdmittedEnding(t) {
  const f = await tapLocationsFixture(t)
  let release, entered = false
  const gate = new Promise(resolve => { release = resolve })
  t.after(() => release())
  const a = await f.setup(A), b = await f.setup(B, { get: async () => { entered = true; await gate; return { data: { model: { providerID: "openai" } } } } })
  const ending = tapLocationEvent(1, "session.execution.succeeded", B)
  f.bus.publish(ending)
  await tapLocationsEventually(() => entered)
  assert.equal(a.lookups.length, 0, "exact directory+workspace selects B's lookup, not first location A")
  const disposal = a.dispose()
  f.bus.publish(ending) // both streams can receive an overlapping exact event
  release()
  await disposal
  const rows = await f.until(rows => rows.some(r => r.event_id === ending.id))
  // A subsequent distinct end is also valid; exact dedup is not a time/seq cap.
  f.bus.publish(tapLocationEvent(2, "session.execution.failed", B))
  const final = await f.until(rows => rows.some(r => r.event_id === "evt_locations_2"))
  assert.equal(final.filter(r => r.event_id === ending.id).length, 1)
  assert.equal(b.lookups.length, 1)
  assert.equal(rows.find(r => r.event_id === ending.id).plugin_generation, b.request()["x-oc-observe-plugin-generation"])
}
test("handoff keeps an admitted ending and deduplicates the same event during a pending location lookup", testTapHandoffPreservesAdmittedEnding)

async function testTapModuleReloadReportsActualObserver(t) {
  const f = await tapLocationsFixture(t)
  const reload = join(f.home, "reload.ts")
  await writeFile(reload, await readFile(new URL("../plugins/openai-usage-tap.ts", import.meta.url), "utf8") + "\n// private changed-module hash fixture\n")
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
  assert.deepEqual(Object.keys(errors[0]).sort(), ["coverage_code", "native_epoch", "observed_at_ms", "plugin_generation", "schema", "source"])
}
test("writer failure stays content-free and is the actual shared next-call state", testTapSharedWriterFailure)
