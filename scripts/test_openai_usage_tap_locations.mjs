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
    const ctx = { location, rpc: { register: (definition, handlers) => bus.registerRPC(definition, handlers, location) }, session: {
      hook: async (name, fn, filter) => {
        if (failHook) throw new Error("synthetic registration failure")
        hooks.push({ name, fn, filter })
      },
      get: async input => { lookups.push(input); return get ? get(input) : { data: { model: { providerID: "openai" } } } },
    }, event: { subscribe: options => bus.subscribe(options.signal, scoped) } }
    const cleanup = await Plugin.setup(ctx)
    const result = { hooks, lookups,
      request(sid = "ses_locations") {
        const beforeRPC = bus.rpcRegistrations
        const event = { sessionID: sid, model: { providerID: "openai", id: "test" },
          baseURL: "http://127.0.0.1:49991/openai/v1", headers: { "session-id": "cache-parent" }, agent: "test", kind: "primary" }
        for (const field of ["request", "response", "body"]) Object.defineProperty(event, field, { get() { throw Error("no body access") } })
        assert.equal(hooks[0].fn(event), undefined, "no async callback or observer I/O wait")
        assert.equal(bus.rpcRegistrations, beforeRPC, "model.request does no lifecycle RPC I/O")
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
    assert.equal(bus.rpcRegistrations, 0, "setup-scoped private publishers are released")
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

async function testTapQueuedDistinctEndingAcrossOwnerDisposal(t, disposeOwner) {
  const f = await tapLocationsFixture(t)
  let release, entered = false
  const gate = new Promise(resolve => { release = resolve })
  // Release a failed fixture before its normal disposal/readback cleanup.
  t.after(() => release())
  const a = await f.setup(A), b = await f.setup(B, { get: async ({ sessionID }) => {
    if (sessionID === "ses_queued_lookup") { entered = true; await gate }
    return { data: { model: { providerID: "openai" } } }
  } })
  const headers = b.request("ses_metadata_only")
  const ending = (id, sessionID) => ({
    id, type: "session.execution.succeeded", created: 1001, location: { ...B },
    durable: { aggregateID: sessionID, seq: 1 }, data: { sessionID },
  })
  const lookup = ending("evt_queued_lookup", "ses_queued_lookup")
  const needed = ending("evt_queued_needed_end", "ses_queued_needed")
  const marker = ending("evt_queued_marker", "ses_queued_marker")
  f.bus.publish(lookup)
  await tapLocationsEventually(() => entered)
  assert.equal(a.lookups.length, 0, "exact directory and workspace still attribute B's lookup")
  assert.equal(f.bus.active, 1)
  f.bus.publish(needed)
  const firstAdmission = f.bus.received.find(r => r.eventID === lookup.id)
  const queuedAdmission = f.bus.received.find(r => r.eventID === needed.id)
  assert.ok(firstAdmission && queuedAdmission)
  assert.equal(queuedAdmission.subscription, firstAdmission.subscription,
    "the distinct ending reached the existing subscription before any cleanup, not a replacement replay")
  assert.equal(f.bus.closedQueued.length, 0)
  assert.deepEqual(b.lookups.map(r => r.sessionID), [lookup.data.sessionID], "the second ending waits behind the genuine lookup")
  // Dispose immediately after witnessed bus receipt, without redelivering the
  // needed ending or giving the replacement a chance to observe its publication.
  if (disposeOwner) await a.dispose()
  assert.equal(f.bus.active, 1, "B remains attached after the subscriber owner's scope closes")
  release()
  f.bus.publish(marker)
  const final = await f.until(rows => rows.some(r => r.event_id === marker.id))
  const ids = [lookup.id, needed.id, marker.id]
  assert.deepEqual(final.filter(r => r.event_id).map(r => r.event_id), ids,
    "durable later marker must follow both the in-flight ending and the distinct previously received ending exactly once")
  for (const id of ids) assert.equal(final.filter(r => r.event_id === id).length, 1)
  assert.deepEqual(f.bus.closedQueued, [], "the old iterator must not discard the queued ending")
  assert.deepEqual(final.map(r => r.observation_seq), final.map((_, i) => i + 1), "one serialized generation sequence")
  assert.equal(final.filter(r => r.type === "observation.generation.started").length, 1)
  assert.equal(final.filter(r => r.type === "observation.generation.retired").length, 0)
  assert.equal(final.filter(r => r.coverage_code).length, 0, "available valid evidence is retained, not replaced by a gap warning")
  for (const row of final) {
    assert.equal(row.native_epoch, headers["x-oc-observe-native-epoch"])
    assert.equal(row.plugin_generation, headers["x-oc-observe-plugin-generation"])
    assert.equal(row.plugin_hash, headers["x-oc-observe-plugin-hash"])
    assert.ok(Number.isFinite(row.observed_at_ms))
  }
  for (const row of final.filter(r => r.event_id)) {
    assert.equal(row.type, "session.execution.succeeded")
    assert.equal(row.created, 1001)
    assert.equal(row.aggregate_id, row.session_id)
    assert.equal(row.aggregate_seq, 1)
  }
  const after = b.request("ses_metadata_only")
  assert.equal(after["x-oc-observe-native-state"], "observing")
  assert.equal(after["x-oc-observe-plugin-generation"], headers["x-oc-observe-plugin-generation"])
  assert.equal(after["x-oc-observe-plugin-hash"], headers["x-oc-observe-plugin-hash"])
}

async function testTapQueuedEndingNoDisposal(t) {
  await testTapQueuedDistinctEndingAcrossOwnerDisposal(t, false)
}
test("distinct native ending received behind a lookup survives without disposal", testTapQueuedEndingNoDisposal)

async function testTapQueuedEndingOwnerDisposal(t) {
  await testTapQueuedDistinctEndingAcrossOwnerDisposal(t, true)
}
test("distinct native ending received behind a lookup survives subscriber-owner disposal", testTapQueuedEndingOwnerDisposal)

async function testTapReceivedBacklogSurvivesOwnerDisposal(t, disposeOwner) {
  let release, entered = false
  const gate = new Promise(resolve => { release = resolve })
  t.after(() => release())
  const f = await tapLocationsFixture(t)
  const a = await f.setup(A), b = await f.setup(B, { get: async ({ sessionID }) => {
    if (sessionID === "ses_backlog_lookup") { entered = true; await gate }
    return { data: { model: { providerID: "openai" } } }
  } })
  const header = b.request("ses_backlog_metadata")
  const ending = (id, sessionID) => ({ id, type: "session.execution.succeeded", created: 1001,
    location: { ...B }, durable: { aggregateID: sessionID, seq: 1 }, data: { sessionID } })
  const held = ending("evt_backlog_lookup", "ses_backlog_lookup")
  const first = ending("evt_backlog_first_needed", "ses_backlog_first")
  const second = ending("evt_backlog_second_needed", "ses_backlog_second")
  const marker = ending("evt_backlog_marker", "ses_backlog_marker")
  f.bus.publish(held)
  await tapLocationsEventually(() => entered)
  assert.equal(f.bus.active, 1)
  // No replay or yield: both different endings reach the original subscription;
  // the second is positively witnessed still buffered when disposal starts.
  f.bus.publish(first)
  f.bus.publish(second)
  const receipts = f.bus.received.slice()
  assert.deepEqual(receipts.map(r => r.eventID), [held.id, first.id, second.id])
  assert.ok(receipts.every(r => r.subscription === receipts[0].subscription))
  const oldQueue = receipts[0].subscription.queuedIDs()
  assert.ok(oldQueue.includes(second.id), "a different received ending remains in the old iterator queue")
  assert.deepEqual(b.lookups.map(r => r.sessionID), [held.data.sessionID])
  assert.equal(f.bus.closedQueued.length, 0)
  if (disposeOwner) await a.dispose()
  assert.equal(f.bus.active, 1)
  assert.deepEqual(b.lookups.map(r => r.sessionID), [held.data.sessionID], "cleanup does not wait for pending identity enrichment")
  release()
  f.bus.publish(marker)
  const final = await f.until(rows => rows.some(r => r.event_id === marker.id))
  const ids = [held.id, first.id, second.id, marker.id]
  assert.deepEqual(final.filter(r => r.event_id).map(r => r.event_id), ids,
    "every received ending must precede the durable later marker exactly once")
  for (const id of ids) assert.equal(final.filter(r => r.event_id === id).length, 1)
  assert.deepEqual(f.bus.closedQueued, [], "no received needed fact can be discarded on scope return")
  assert.deepEqual(final.map(r => r.observation_seq), final.map((_, i) => i + 1))
  assert.equal(final.filter(r => r.coverage_code).length, 0)
  assert.equal(final.filter(r => r.type === "observation.generation.started").length, 1)
  assert.equal(final.filter(r => r.type === "observation.generation.retired").length, 0)
  for (const row of final) {
    assert.equal(row.native_epoch, header["x-oc-observe-native-epoch"])
    assert.equal(row.plugin_generation, header["x-oc-observe-plugin-generation"])
    assert.equal(row.plugin_hash, header["x-oc-observe-plugin-hash"])
  }
  for (const row of final.filter(r => r.event_id)) {
    assert.equal(row.type, "session.execution.succeeded")
    assert.equal(row.created, 1001)
    assert.equal(row.aggregate_id, row.session_id)
    assert.equal(row.aggregate_seq, 1)
  }
  const after = b.request("ses_backlog_metadata")
  assert.equal(after["x-oc-observe-native-state"], "observing")
  assert.equal(after["x-oc-observe-plugin-generation"], header["x-oc-observe-plugin-generation"])
  assert.equal(after["x-oc-observe-plugin-hash"], header["x-oc-observe-plugin-hash"])
  assert.doesNotMatch(JSON.stringify(final), /rpc_boundary_|boundary_id|stream-native-observer/)
}

async function testTapReceivedBacklogNoDisposal(t) {
  await testTapReceivedBacklogSurvivesOwnerDisposal(t, false)
}
test("two distinct endings already received before immediate disposal survive without disposal", testTapReceivedBacklogNoDisposal)

async function testTapReceivedBacklogOwnerDisposal(t) {
  await testTapReceivedBacklogSurvivesOwnerDisposal(t, true)
}
test("two distinct endings already received before immediate disposal survive owner disposal", testTapReceivedBacklogOwnerDisposal)

async function testTapHandoffRequiresExactPositiveBoundary(t) {
  let release, boundary
  const gate = new Promise(resolve => { release = resolve })
  t.after(() => release())
  const f = await tapLocationsFixture(t)
  const a = await f.setup(A), b = await f.setup(B)
  const header = b.request()
  f.bus.beforeHandoff = async marker => {
    boundary = marker
    // The survivor can receive a newer fact before the old feed reads its
    // buffered prefix; it must not overtake that prefix in shared processing.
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
  // Positively observe another valid native fact during the pending boundary;
  // an unrelated marker must not retire that still-draining old subscription.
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
}
test("subscriber scope return requires its exact ephemeral FIFO boundary, not an unrelated marker", testTapHandoffRequiresExactPositiveBoundary)

async function testTapModuleReloadReportsActualObserver(t) {
  const f = await tapLocationsFixture(t)
  const reload = join(f.home, "reload.ts")
  const tapSource = (await readFile(new URL("../plugins/openai-usage-tap.ts", import.meta.url), "utf8"))
    .replace('"./companion-schema.ts"', `"${new URL("../plugins/companion-schema.ts", import.meta.url).href}"`)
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
