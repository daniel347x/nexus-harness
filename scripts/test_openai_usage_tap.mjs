// Exercise the entire registration inventory and callback return contract, not source-string absence.
import assert from "node:assert/strict"
import test from "node:test"
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises"
import { join } from "node:path"

async function fixture(t, root) {
  const home = root || await mkdtemp(join(process.env.TMPDIR || "/tmp/opencode", "stall-plugin-test."))
  process.env.OC_STREAM_NATIVE_ROOT = join(home, "native")
  process.env.OPENCODE_PROBE_PROXY_URL = "http://127.0.0.1:49991"
  const { default: Plugin } = await import(`../plugins/openai-usage-tap.ts?test=${Math.random()}`)
  const queued = [], waiting = []
  let closed = 0, subscriptions = 0, lookup = 0
  const iterator = {
    next() { return queued.length ? Promise.resolve({ value: queued.shift(), done: false }) : new Promise(resolve => waiting.push(resolve)) },
    return() { closed++; while (waiting.length) waiting.shift()({ done: true }); return Promise.resolve({ done: true }) },
  }
  const inventory = []
  const cleanup = await Plugin.setup({
    rpc: { async register(definition, handlers) {
      assert.deepEqual(definition.methods, {})
      assert.deepEqual(handlers, {})
      return { events: { async emit(name, data) {
        const event = { id: "rpc_single_boundary", type: `rpc.${definition.id}.${name}`, created: 1001, data }
        if (waiting.length) waiting.shift()({ done: false, value: event }); else queued.push(event)
      } }, async dispose() {} }
    } },
    session: {
      hook: async (name, fn, filter) => { inventory.push({ name, fn, filter }) },
      get: async () => { lookup++; return { data: { model: { providerID: "openai" } } } },
    },
    event: { subscribe(options) {
      subscriptions++
      options.signal.addEventListener("abort", () => { void iterator.return() })
      return { [Symbol.asyncIterator]: () => iterator }
    } },
  })
  t.after(async () => {
    await cleanup?.()
    if (typeof cleanup === "function") await result.rows(rows => rows.some(r => r.type === "observation.generation.retired"))
    await rm(home, { recursive: true, force: true })
  })
  const result = { Plugin, inventory, cleanup, home, get closed() { return closed }, get lookup() { return lookup },
    get subscriptions() { return subscriptions },
    push(event) { if (waiting.length) waiting.shift()({ done: false, value: event }); else queued.push(event) },
    async rows(wanted) {
      const limit = Date.now() + 5000
      while (Date.now() < limit) {
        try {
          const epoch = (await readdir(join(home, "native")))[0]
          const gen = (await readdir(join(home, "native", epoch)))[0]
          const rows = (await readFile(join(home, "native", epoch, gen), "utf8")).trim().split("\n").map(JSON.parse)
          if (wanted(rows)) return rows
        } catch { /* incomplete asynchronous write, not a work policy */ }
        await new Promise(resolve => setTimeout(resolve, 10))
      }
      assert.fail("native scalar fixture did not arrive")
    },
  }
  return result
}

function event(seq, type, data) {
  return { id: `evt_${seq}`, type, created: 1000 + seq, durable: { aggregateID: "ses_test", seq },
    data: { sessionID: "ses_test", assistantMessageID: "msg_test", ...data },
    metadata: { never: "SECRET_SENTINEL" } }
}

test("one model.request registration, one scoped subscription, no response ownership or callback Promise", async t => {
  const f = await fixture(t)
  assert.equal(f.Plugin.id, "opencode-companion.openai-usage-tap")
  assert.deepEqual(f.inventory.map(({ name, filter }) => ({ name, filter })), [{ name: "model.request", filter: { providerID: "openai" } }])
  assert.equal(f.subscriptions, 1)
  assert.equal(typeof f.cleanup, "function")
  const model = { providerID: "openai", id: "gpt-test", variant: "xhigh" }
  const headers = { "session-id": "cache-parent", Authorization: "synthetic" }
  const e = { model, baseURL: "http://127.0.0.1:49991/openai/v1", headers, sessionID: "ses_test", agent: "test", kind: "primary" }
  for (const key of ["request", "response", "body"]) Object.defineProperty(e, key, { get() { throw Error("must never inspect a body") } })
  const result = f.inventory[0].fn(e)
  assert.equal(result, undefined)
  assert.equal(e.headers, headers)
  assert.equal(e.model, model)
  assert.equal(headers["session-id"], "cache-parent")
  assert.equal(headers.Authorization, "synthetic")
  assert.equal(headers["x-oc-observe-schema"], "2")
  assert.equal(headers["x-oc-observe-model"], "openai/gpt-test#xhigh")
  assert.equal(headers["x-oc-observe-kind"], "primary")
  assert.match(headers["x-oc-observe-plugin-hash"], /^[a-f0-9]{64}$/)
  const call = headers["x-oc-observe-call-id"]
  f.inventory[0].fn(e)
  assert.notEqual(headers["x-oc-observe-call-id"], call)
  assert.equal(f.lookup, 0, "the model hook must perform no I/O")
  await f.cleanup()
  assert.ok(f.closed)
})

test("direct/external/wrong-port/wrong-route and unrelated-provider traffic is untouched", async t => {
  const f = await fixture(t)
  for (const [providerID, baseURL] of [["openai", undefined], ["openai", "https://api.openai.com/v1"],
    ["openai", "http://example.com:49991/openai/v1"], ["openai", "http://127.0.0.1:49992/openai/v1"],
    ["openai", "http://127.0.0.1:49991/openrouter/v1"], ["openrouter", "http://127.0.0.1:49991/openai/v1"]]) {
    const e = { model: { providerID, id: "test" }, baseURL, headers: { keep: "unchanged" } }
    const before = structuredClone(e)
    assert.equal(f.inventory[0].fn(e), undefined)
    assert.deepEqual(e, before)
  }
})

test("native fact whitelist strips text, arguments, results, arbitrary states and error messages before disk", async t => {
  const f = await fixture(t)
  f.push(event(1, "session.step.started", { agent: "test", model: { providerID: "openai", id: "gpt-test" }, started: 999 }))
  f.push(event(2, "session.reasoning.started", { state: { itemId: "rs_test", reasoningEncryptedContent: "SECRET_SENTINEL" } }))
  f.push(event(3, "session.tool.input.started", { id: "call_test", name: "never-retained" }))
  f.push(event(4, "session.tool.called", { id: "call_test", input: { text: "SECRET_SENTINEL" }, state: { itemId: "fc_test", private: "SECRET_SENTINEL" } }))
  f.push(event(5, "session.tool.success", { id: "call_test", content: [{ text: "SECRET_SENTINEL" }], metadata: { secret: "SECRET_SENTINEL" } }))
  f.push(event(6, "session.step.streamed", {}))
  f.push(event(7, "session.step.failed", { error: { message: "SECRET_SENTINEL" }, providerState: { responseId: "resp_test", secret: "SECRET_SENTINEL" } }))
  f.push(event(8, "session.execution.failed", { error: { message: "SECRET_SENTINEL" } }))
  const rows = await f.rows(rows => rows.some(r => r.type === "session.execution.failed"))
  assert.equal(rows.length, 9)
  assert.doesNotMatch(JSON.stringify(rows), /SECRET_SENTINEL|never-retained|reasoningEncryptedContent/)
  assert.deepEqual(rows.map(r => r.observation_seq), [1, 2, 3, 4, 5, 6, 7, 8, 9])
  assert.equal(rows.find(r => r.type === "session.tool.input.started").provider_call_id, "call_test")
  assert.equal(rows.find(r => r.type === "session.reasoning.started").item_id, "rs_test")
  assert.equal(rows.find(r => r.type === "session.step.failed").response_id, "resp_test")
  assert.ok(rows.every(r => r.schema === 2 && r.native_epoch && r.plugin_generation && r.source === "native"))
  f.push(event(9, "session.step.started", { model: { providerID: "openrouter", id: "other" } }))
  f.push(event(10, "session.tool.called", { id: "foreign" }))
  await f.cleanup()
})

test("OpenCode 2.2's native field carries item and response ids, still scalar-only", async t => {
  const f = await fixture(t)
  f.push(event(1, "session.step.started", { agent: "test", model: { providerID: "openai", id: "gpt-test" }, started: 999 }))
  f.push(event(2, "session.reasoning.started", { native: { itemId: "rs_native", reasoningEncryptedContent: "SECRET_SENTINEL" } }))
  f.push(event(3, "session.tool.called", { id: "call_native", input: { text: "SECRET_SENTINEL" }, native: { itemId: "fc_native" } }))
  f.push(event(4, "session.text.ended", { text: "SECRET_SENTINEL", native: { itemId: "msg_native" } }))
  f.push(event(5, "session.step.ended", { native: { responseId: "resp_native", secret: "SECRET_SENTINEL" } }))
  f.push(event(6, "session.execution.succeeded", {}))
  const rows = await f.rows(rows => rows.some(r => r.type === "session.execution.succeeded"))
  assert.doesNotMatch(JSON.stringify(rows), /SECRET_SENTINEL|reasoningEncryptedContent/)
  assert.equal(rows.find(r => r.type === "session.reasoning.started").item_id, "rs_native")
  assert.equal(rows.find(r => r.type === "session.tool.called").item_id, "fc_native")
  assert.equal(rows.find(r => r.type === "session.text.ended").item_id, "msg_native")
  assert.equal(rows.find(r => r.type === "session.step.ended").response_id, "resp_native")
  await f.cleanup()
})

test("gap, reused assistant generations and execution-end after a hot-load gap stay scalar", async t => {
  const f = await fixture(t)
  f.push(event(1, "session.step.started", { model: { providerID: "openai", id: "test" } }))
  f.push(event(3, "session.step.streamed", {}))
  f.push(event(4, "session.step.started", { model: { providerID: "openai", id: "test" } }))
  const rows = await f.rows(rows => rows.filter(r => r.type === "session.step.started").length === 2)
  assert.equal(rows.filter(r => r.type === "observation.generation.gap").length, 1)
  assert.deepEqual(rows.filter(r => r.type === "session.step.started").map(r => r.event_id), ["evt_1", "evt_4"])
  await f.cleanup() // end this independent fixture's process-observer lifetime
  const g = await fixture(t)
  g.push(event(7, "session.execution.succeeded", {}))
  await g.rows(rows => rows.some(r => r.type === "session.execution.succeeded"))
  assert.equal(g.lookup, 1, "unknown session gets only a metadata identity lookup off-path")
})
