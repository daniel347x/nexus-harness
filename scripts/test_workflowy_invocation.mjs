// Exercise the actual registered hooks and fetch wrapper, with inert contract-shaped JSON/SSE peers.
// node --test scripts/test_workflowy_invocation.mjs
import assert from "node:assert/strict"
import test from "node:test"
const { default: Plugin } = await import(process.env.WORKFLOWY_INVOCATION_PLUGIN ?? "../plugins/mcp-fetch-timeout.ts")

const STATE = Symbol.for("opencode-companion.mcp-fetch-timeout")
const META = "workflowy-nexus/invocation"
const URL = "http://127.0.0.1:18987/mcp"
const originalFetch = globalThis.fetch
const keyPattern = /^nxi1-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const result = (id, value = { content: [{ type: "text", text: "one effect" }] }) =>
  Response.json({ jsonrpc: "2.0", id, result: value })
const failure = (code, extra = {}) => {
  const value = { success: false, error: { code, ...extra } }
  return { isError: true, structuredContent: value, content: [{ type: "text", text: JSON.stringify(value) }] }
}
function event(id, input = { verb: "append_note", params: { node_handle: "abc", text: "same" } }, sessionID = "ses_one") {
  return { tool: "workflowy_node", sessionID, messageID: `msg_${id}`, id: `call_${id}`, input }
}

async function fixture(peer, { capable = true, session = "session-one", initializeSSE = false } = {}) {
  delete globalThis[STATE]
  const sent = []
  const hooks = {}
  globalThis.fetch = Object.assign(async (input, init) => {
    const frame = typeof init?.body === "string" ? JSON.parse(init.body) : undefined
    sent.push({ input, init, frame })
    if (frame?.method === "initialize") {
      const reply = { jsonrpc: "2.0", id: frame.id, result: {
        protocolVersion: "2025-11-25", capabilities: { tools: {} }, serverInfo: { name: "fixture", version: "1" },
        ...(capable ? { _meta: { [META]: { protocol: 1 } } } : {}),
      } }
      const headers = session ? { "mcp-session-id": session } : {}
      return initializeSSE
        ? new Response(`: priming\r\n\r\nevent: message\r\ndata: ${JSON.stringify(reply)}\r\n\r\n`,
          { headers: { ...headers, "content-type": "text/event-stream" } })
        : Response.json(reply, { headers })
    }
    return peer(input, init, frame, sent)
  }, { preconnect: () => "preconnect-preserved" })
  await Plugin.setup({
    tool: { hook: async (name, callback) => { hooks[name] = callback } },
    mcp: { transform: async (callback) => callback({ list: () => [
      ["workflowy", { type: "remote", url: URL }],
      ["other", { type: "remote", url: "http://127.0.0.1:18988/mcp" }],
    ] }) },
  })
  await globalThis.fetch(URL, { method: "POST", body: JSON.stringify({ jsonrpc: "2.0", id: 0, method: "initialize" }) })
  const headers = { "mcp-protocol-version": "2025-11-25", ...(session ? { "mcp-session-id": session } : {}) }
  return {
    sent, hooks,
    before: (e) => hooks["execute.before"](e),
    after: (e, status = "completed", message = "transport failure") => hooks["execute.after"]({ ...e, status, error: { message } }),
    call: (e, id = 1, init = {}) => globalThis.fetch(URL, {
      method: "POST", headers, ...init,
      body: JSON.stringify({ jsonrpc: "2.0", id, method: "tools/call", params: { name: "node", arguments: e.input } }),
    }),
    tools: () => sent.filter(({ frame }) => frame?.method === "tools/call"),
  }
}

test.afterEach(() => { globalThis.fetch = originalFetch; delete globalThis[STATE] })

test("hot reload extends a captured timeout-only state without breaking or keying its calls", async () => {
  const calls = []
  const urls = new Set(["http://old.example/mcp"])
  const raw = Object.assign(async (input, init) => {
    calls.push({ input, init })
    return result(JSON.parse(init.body).id)
  }, { preconnect: () => "legacy-extra" })
  const legacy = { urls, original: raw, hits: 7 }
  // This is the old plugin's real closure shape: core can retain this callable
  // even after a later plugin setup. Its `original` is not a mutable dispatch.
  const captured = Object.assign((input, init) => {
    if (init.timeout === undefined && urls.has(input)) {
      legacy.hits++
      return raw(input, { ...init, timeout: false })
    }
    return raw(input, init)
  }, { preconnect: raw.preconnect })
  globalThis[STATE] = legacy
  globalThis.fetch = captured
  const hooks = {}
  const setup = () => Plugin.setup({
    tool: { hook: async (name, callback) => { hooks[name] = callback } },
    mcp: { transform: async (callback) => callback({ list: () => [["workflowy", { type: "remote", url: URL }]] }) },
  })
  await setup()
  assert.equal(globalThis[STATE], legacy)
  assert.equal(globalThis.fetch, captured, "never stack another wrapper over core's stale capture")
  assert.equal(legacy.urls, urls)
  assert.equal(legacy.original, raw)
  assert.equal(legacy.hits, 7)
  assert.ok(legacy.workflowy instanceof Set)
  assert.ok(legacy.capabilities instanceof Map)
  assert.ok(legacy.invocations instanceof Map)
  assert.equal(legacy.invocationTransport, false)
  const e = event("legacy-hot")
  const input = e.input
  hooks["execute.before"](e)
  assert.equal(e.input, input, "the old transport cannot capability-filter a carrier")
  await captured(URL, { method: "POST", body: JSON.stringify({ id: 1, params: { arguments: e.input } }) })
  assert.equal(calls[0].init.timeout, false)
  assert.equal(JSON.parse(calls[0].init.body).params.arguments.params._nexus, undefined)
  assert.equal(captured.preconnect(), "legacy-extra")
  await setup()
  assert.equal(legacy.invocationTransport, false, "a second reload does not bless the unchanged old callable")
  assert.equal(globalThis.fetch, captured)
})

test("reload of an invocation-aware state retains its live maps and execution seam", async () => {
  const f = await fixture((_input, _init, frame) => result(frame.id))
  const state = globalThis[STATE]
  const wrapped = globalThis.fetch
  const maps = [state.urls, state.workflowy, state.capabilities, state.invocations]
  // Model a previous invocation-aware release, before the additive flag existed.
  delete state.invocationTransport
  await Plugin.setup({ tool: { hook: async () => {} }, mcp: { transform: async () => {} } })
  assert.equal(globalThis.fetch, wrapped)
  assert.equal(state.invocationTransport, true)
  assert.deepEqual([state.urls, state.workflowy, state.capabilities, state.invocations], maps)
  const e = event("retained-aware")
  f.before(e)
  await f.call(e)
  assert.match(f.tools()[0].frame.params.arguments.params._nexus.invocation_id, keyPattern)
})

test("one UUID per logical call; core-style 404 replay reuses it, intentional identical calls do not", async () => {
  let calls = 0
  const f = await fixture((_input, _init, frame) => ++calls === 1 ? new Response("Session not found", { status: 404 }) : result(frame.id))
  const input = event("first").input
  const e = event("first", input)
  f.before(e)
  const key = e.input.params._nexus.invocation_id
  assert.match(key, keyPattern)
  assert.equal(input.params._nexus, undefined, "do not mutate the model's original input")
  assert.equal((await f.call(e)).status, 404)
  assert.equal((await f.call(e, 2)).status, 200)
  assert.deepEqual(f.tools().map((x) => x.frame.params.arguments.params._nexus), [
    { protocol: 1, invocation_id: key, intent: "invoke" }, { protocol: 1, invocation_id: key, intent: "invoke" },
  ])
  f.after(e)
  const next = event("intentional", input)
  f.before(next)
  assert.notEqual(next.input.params._nexus.invocation_id, key)
  assert.equal(globalThis.fetch.preconnect(), "preconnect-preserved")
})

test("ambiguous lost write reply recovers the same key; a recovery miss is delivered unchanged", async () => {
  let count = 0
  let effects = 0
  const unknown = failure("upstream_outcome_unknown", { outcome: "unknown", recovery: "read_back_before_retry" })
  const f = await fixture((_input, _init, frame) => {
    const carrier = frame.params.arguments.params._nexus
    if (++count === 1) {
      effects++
      assert.equal(carrier.intent, "invoke")
      throw Object.assign(new Error("reset after send"), { code: "ECONNRESET" })
    }
    assert.equal(carrier.intent, "recover")
    return result(frame.id, unknown)
  })
  const e = event("lost")
  f.before(e)
  const response = await f.call(e)
  assert.deepEqual((await response.json()).result, unknown)
  assert.equal(effects, 1)
  assert.equal(new Set(f.tools().map((x) => x.frame.params.arguments.params._nexus.invocation_id)).size, 1)
  f.after(e, "error", unknown.content[0].text)
  const next = event("after-unknown")
  f.before(next)
  assert.notEqual(next.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
})

test("SSE priming/progress and an incomplete lost stream are not conclusive replies", async () => {
  let count = 0
  const f = await fixture((_input, _init, frame) => {
    if (++count === 1) return new Response('id: p\n\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n',
      { headers: { "content-type": "text/event-stream" } })
    const reply = { jsonrpc: "2.0", id: frame.id, result: { content: [{ type: "text", text: "receipt" }] } }
    const bytes = `: alive\r\n\r\nevent: message\r\ndata: ${JSON.stringify(reply)}\r\n\r\n`
    return new Response(bytes, { headers: { "content-type": "text/event-stream" } })
  }, { initializeSSE: true })
  const e = event("sse")
  f.before(e)
  assert.match(await (await f.call(e)).text(), /receipt/)
  assert.deepEqual(f.tools().map((x) => x.frame.params.arguments.params._nexus.intent), ["invoke", "recover"])
})

test("typed restarting retries same key after retry_after; conflict and completed failures never retry", async () => {
  for (const terminal of [failure("invocation_key_conflict", { outcome: "not_sent" }), failure("domain_failure")]) {
    let count = 0
    const f = await fixture((_input, _init, frame) => result(frame.id, ++count === 1
      ? failure("restarting", { outcome: "not_sent", retry_after: 0.002 }) : terminal))
    const e = event("drain")
    f.before(e)
    assert.deepEqual((await (await f.call(e)).json()).result, terminal)
    assert.equal(count, 2)
    assert.deepEqual(f.tools().map((x) => x.frame.params.arguments.params._nexus.intent), ["invoke", "invoke"])
    f.after(e, "error", terminal.content[0].text)
    const next = event("resolved")
    f.before(next)
    assert.notEqual(next.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
  }
})

test("a successful payload containing error-shaped data is not a typed refusal", async () => {
  let count = 0
  const payload = { structuredContent: { error: { code: "restarting", outcome: "not_sent", retry_after: 1 } },
    content: [{ type: "text", text: "ordinary successful data" }] }
  const f = await fixture((_input, _init, frame) => { count++; return result(frame.id, payload) })
  const e = event("data-not-error")
  f.before(e)
  assert.deepEqual((await (await f.call(e)).json()).result, payload)
  assert.equal(count, 1)
})

test("capability is per session: old daemon is usable unkeyed, including zero-arg and lexical string params", async () => {
  const f = await fixture((_input, _init, frame) => result(frame.id), { capable: false })
  for (const input of [{}, { verb: "read", params: '{ "big": 9007199254740993, "x": 1.2300 }' }]) {
    const e = event(JSON.stringify(input), input)
    f.before(e)
    await f.call(e)
    assert.deepEqual(f.tools().at(-1).frame.params.arguments, input)
  }
  const e = event("other-session")
  f.before(e)
  globalThis[STATE].capabilities.set(JSON.stringify([URL, "different-session"]), true)
  await f.call(e)
  assert.equal(f.tools().at(-1).frame.params.arguments.params._nexus, undefined)
})

test("forbidden _nexus rolls back to unkeyed via typed extra.parameters without executing twice", async () => {
  let count = 0
  const f = await fixture((_input, _init, frame) => result(frame.id, ++count === 1
    ? failure("forbidden_parameter", { message: "unknown key", extra: { parameters: ["_nexus"] } }) : undefined))
  const e = event("rollback")
  f.before(e)
  await f.call(e)
  assert.match(f.tools()[0].frame.params.arguments.params._nexus.invocation_id, keyPattern)
  assert.equal(f.tools()[1].frame.params.arguments.params._nexus, undefined)
  assert.equal(count, 2)
})

test("forbidden_parameter without typed _nexus in extra.parameters does not roll back", async () => {
  for (const fault of [
    failure("forbidden_parameter", { message: "forbidden parameter '_nexus'" }),
    failure("forbidden_parameter", { message: "mentions _nexus", extra: { parameters: ["other_param"] } }),
  ]) {
    let count = 0
    const f = await fixture((_input, _init, frame) => { count++; return result(frame.id, fault) })
    const e = event("no-rollback")
    f.before(e)
    const response = await f.call(e)
    assert.deepEqual((await response.json()).result, fault)
    assert.equal(count, 1)
  }
})

test("a possibly executed key NEVER becomes an unkeyed recovery on rollback", async () => {
  let count = 0
  const f = await fixture((_input, _init, frame) => {
    count++
    throw Object.assign(new Error("sent; reset"), { code: "ECONNRESET" })
  })
  const e = event("cannot-recover")
  f.before(e)
  const controller = new AbortController()
  setTimeout(() => controller.abort(), 20)
  await assert.rejects(f.call(e, 1, { signal: controller.signal }))
  f.after(e, "error")
  globalThis[STATE].capabilities.clear()
  const next = event("new-model-call")
  f.before(next)
  const response = await f.call(next)
  assert.equal((await response.json()).result.structuredContent.error.code, "upstream_outcome_unknown")
  assert.equal(count, 1)
  assert.equal(next.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
})

test("after timeout, byte-identical model re-issue adopts recover; session/argument changes and concurrent calls do not", async () => {
  const f = await fixture((_input, _init, _frame) => { throw new Error("ambiguous") })
  const e = event("first")
  f.before(e)
  const simultaneous = event("concurrent")
  f.before(simultaneous)
  assert.notEqual(simultaneous.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
  const controller = new AbortController()
  setTimeout(() => controller.abort(), 20)
  await assert.rejects(f.call(e, 1, { signal: controller.signal }))
  f.after(e, "error")
  for (const different of [event("other-session", undefined, "ses_other"), event("other-args", { verb: "append_note", params: { text: "other" } })]) {
    f.before(different)
    assert.notEqual(different.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
  }
  const next = event("reissued")
  f.before(next)
  assert.equal(next.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
  assert.equal(next.input.params._nexus.intent, "recover")
})

test("failed reconnect after a refused 404 retains invoke, not an unknown recovery", async () => {
  const f = await fixture(() => new Response("no session", { status: 404 }))
  const e = event("404")
  f.before(e)
  await f.call(e)
  f.after(e, "error")
  const next = event("reissued")
  f.before(next)
  assert.equal(next.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
  assert.equal(next.input.params._nexus.intent, "invoke")
})

test("an abort while waiting after typed not-sent keeps invoke for the model re-issue", async () => {
  const f = await fixture((_input, _init, frame) => result(frame.id,
    failure("restarting", { outcome: "not_sent", retry_after: 1 })))
  const e = event("refused-then-aborted")
  f.before(e)
  const controller = new AbortController()
  setTimeout(() => controller.abort(), 20)
  await assert.rejects(f.call(e, 1, { signal: controller.signal }))
  f.after(e, "error", "Request timed out")
  const next = event("model-retries-refused")
  f.before(next)
  assert.equal(next.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
  assert.equal(next.input.params._nexus.intent, "invoke")
})

test("a reply seen by the fetch wrapper but lost by core's sibling close still adopts recover", async () => {
  const f = await fixture((_input, _init, frame) => result(frame.id))
  const e = event("parsed-but-lost")
  f.before(e)
  await f.call(e)
  f.after(e, "error", "Connection closed")
  const next = event("model-retries")
  f.before(next)
  assert.equal(next.input.params._nexus.invocation_id, e.input.params._nexus.invocation_id)
  assert.equal(next.input.params._nexus.intent, "recover")
})

test("refused TCP is not-sent, and a lost keyed reply returns its retained receipt with only one effect", async () => {
  let count = 0
  let effects = 0
  const receipt = { content: [{ type: "text", text: "original handle + etch-unique-job" }],
    _meta: { [META]: { protocol: 1, state: "completed", replayed: true, retained: true } } }
  const f = await fixture((_input, _init, frame) => {
    count++
    const intent = frame.params.arguments.params._nexus.intent
    if (count === 1) { assert.equal(intent, "invoke"); throw Object.assign(new Error("refused"), { code: "ECONNREFUSED" }) }
    if (count === 2) { effects++; assert.equal(intent, "invoke"); throw Object.assign(new Error("reset"), { code: "ECONNRESET" }) }
    assert.equal(intent, "recover")
    return result(frame.id, receipt)
  })
  const e = event("retained")
  f.before(e)
  assert.deepEqual((await (await f.call(e)).json()).result, receipt)
  assert.equal(effects, 1)
  assert.equal(new Set(f.tools().map((x) => x.frame.params.arguments.params._nexus.invocation_id)).size, 1)
})

test("other tools/plugins are untouched and the existing timeout/abort budgets are preserved", async () => {
  const f = await fixture((_input, _init, frame) => result(frame?.id))
  const e = { ...event("ssh"), tool: "ssh_a100_run_command" }
  const input = e.input
  f.before(e)
  assert.equal(e.input, input)
  const init = { method: "POST", body: "{}", timeout: 3600000 }
  await globalThis.fetch("http://provider.invalid/responses", init)
  assert.equal(f.sent.at(-1).init, init)
  await globalThis.fetch("http://127.0.0.1:18988/mcp", { method: "GET" })
  assert.deepEqual(f.sent.at(-1).init, { method: "GET", timeout: false })
  const keyed = event("workflowy")
  f.before(keyed)
  const controller = new AbortController()
  await f.call(keyed, 1, { signal: controller.signal })
  assert.equal(f.sent.at(-1).init.timeout, false)
  assert.equal(f.sent.at(-1).init.signal, controller.signal)
})

test("capable stateless sessions and zero-arg/string params preserve the carrier without numeric round-trip", async () => {
  const f = await fixture((_input, _init, frame) => result(frame.id), { session: null })
  for (const input of [{}, { verb: "read", params: '{ "big": 9007199254740993, "x": 1.2300 }' }]) {
    const e = event(JSON.stringify(input), input)
    f.before(e)
    await f.call(e)
    const params = f.tools().at(-1).frame.params.arguments.params
    const carrier = typeof params === "string" ? JSON.parse(params)._nexus : params._nexus
    assert.match(carrier.invocation_id, keyPattern)
    if (typeof params === "string") assert.match(params, /9007199254740993, "x": 1\.2300/)
  }
})

function deferred() {
  let resolve
  const promise = new Promise((r) => { resolve = r })
  return { promise, resolve }
}

// Actual registered hooks/fetch; receipt effects and held replies are the synthetic peer boundary.
async function heldRecoveries() {
  const arrivals = []
  const receipts = new Map()
  let effects = 0
  const f = await fixture((_input, init, frame) => {
    const carrier = frame.params.arguments.params._nexus
    if (carrier.intent === "invoke" && !receipts.has(carrier.invocation_id)) {
      receipts.set(carrier.invocation_id, { content: [{ type: "text", text: `effect-${++effects}` }] })
    }
    if (!arrivals.length) {
      arrivals.push({ carrier })
      return new Response("lost after effect", { status: 500 })
    }
    const reply = deferred()
    arrivals.push({ carrier, reply, id: frame.id })
    return new Promise((resolve, reject) => {
      init.signal?.addEventListener("abort", () => reject(init.signal.reason), { once: true })
      reply.promise.then((value) => resolve(value ?? result(frame.id, receipts.get(carrier.invocation_id))))
    })
  })
  const original = event("held-original")
  f.before(original)
  await f.call(original)
  f.after(original, "error")
  return { f, arrivals, receipts, original, effects: () => effects,
    release: (index, value) => arrivals[index].reply.resolve(value) }
}

for (const order of [[1, 2], [2, 1]]) {
  for (const terminal of ["success", "completed-error", "unknown", "conflict"]) {
    test(`held overlapping recoveries retain K, one effect, live transport and terminal delivery: ${order}/${terminal}`, async () => {
      const h = await heldRecoveries()
      const { f, original } = h
      const key = original.input.params._nexus.invocation_id
      const events = [null, event("retry-one"), event("retry-two")]
      const sends = []
      try {
        for (const i of [1, 2]) {
          f.before(events[i])
          sends[i] = f.call(events[i], i + 1)
          // The peer is entered synchronously, but no recovery response has been released.
          assert.equal(h.arrivals.length, i + 1)
        }
        assert.deepEqual(h.arrivals.map((r) => r.carrier.invocation_id), [key, key, key])
        assert.deepEqual(h.arrivals.map((r) => r.carrier.intent), ["invoke", "recover", "recover"])
        assert.equal(h.effects(), 1)
        const first = order[0], last = order[1]
        const payload = terminal === "success" ? h.receipts.get(key) : failure(
          terminal === "unknown" ? "upstream_outcome_unknown" : terminal === "conflict" ? "invocation_key_conflict" : "domain_failure")
        h.release(first, result(first + 1, payload))
        assert.deepEqual((await (await sends[first]).json()).result, payload)
        f.after(events[first], terminal === "success" ? "completed" : "error", payload.content[0].text)
        assert.ok(globalThis[STATE].invocations.has(key), "a live sibling still needs transport lookup after resolution")
        const fresh = event("new-after-delivery")
        f.before(fresh)
        assert.notEqual(fresh.input.params._nexus.invocation_id, key)
        h.release(last)
        await sends[last]
        f.after(events[last], "error", "core closed the stale sibling after parsing")
        const later = event("after-stale-cleanup")
        f.before(later)
        assert.notEqual(later.input.params._nexus.invocation_id, key, "stale ambiguity cannot resurrect resolved K")
        assert.equal(globalThis[STATE].invocations.has(key), false)
      } finally {
        for (let i = 1; i < h.arrivals.length; i++) h.release(i)
        await Promise.allSettled(sends.filter(Boolean))
      }
    })
  }
}

test("lost/aborted recovery cleanup keeps pending siblings and further ambiguous reissues on K", async () => {
  const h = await heldRecoveries()
  const { f, original } = h
  const key = original.input.params._nexus.invocation_id
  const one = event("abort-one"), two = event("live-two")
  const controller = new AbortController()
  const sends = []
  try {
    f.before(one)
    sends.push(f.call(one, 2, { signal: controller.signal }))
    const rejected = assert.rejects(sends[0])
    f.before(two)
    sends.push(f.call(two, 3))
    controller.abort(new Error("owned fixture abort"))
    await rejected
    f.after(one, "error")
    assert.ok(globalThis[STATE].invocations.has(key))
    const three = event("another-ambiguous-recovery")
    f.before(three)
    sends.push(f.call(three, 4))
    assert.deepEqual(h.arrivals.map((r) => r.carrier.invocation_id), [key, key, key, key])
    assert.deepEqual(h.arrivals.map((r) => r.carrier.intent), ["invoke", "recover", "recover", "recover"])
    h.release(2, new Response("lost recovery", { status: 500 }))
    await sends[1]
    f.after(two, "error")
    h.release(3, new Response("no session", { status: 404 }))
    await sends[2]
    f.after(three, "error")
    const four = event("still-sticky-after-refusal")
    f.before(four)
    assert.deepEqual(four.input.params._nexus, { protocol: 1, invocation_id: key, intent: "recover" })
    assert.equal(h.effects(), 1)
  } finally {
    for (let i = 1; i < h.arrivals.length; i++) h.release(i)
    await Promise.allSettled(sends)
  }
})

test("overlapping error evidence is not overwritten by another fetch, and distinct unresolved groups stay ordered", async () => {
  const terminal = failure("domain_failure")
  let count = 0
  const f = await fixture((_input, _init, frame) => ++count <= 2
    ? new Response("lost", { status: 500 }) : count === 3 ? result(frame.id, terminal) : new Response("lost sibling", { status: 500 }))
  const a = event("independent-a"), b = event("independent-b")
  f.before(a); f.before(b)
  const ka = a.input.params._nexus.invocation_id, kb = b.input.params._nexus.invocation_id
  assert.notEqual(ka, kb)
  await f.call(a); await f.call(b)
  f.after(a, "error"); f.after(b, "error")
  const a1 = event("a1"), a2 = event("a2")
  f.before(a1); f.before(a2)
  assert.equal(a1.input.params._nexus.invocation_id, ka)
  assert.equal(a2.input.params._nexus.invocation_id, ka, "first unresolved group is not consumed")
  await f.call(a1)
  // A sibling begins a request after a1's error was parsed, before a1's delivered after-hook.
  await f.call(a2)
  f.after(a1, "error", terminal.content[0].text)
  f.after(a2, "error", "Connection closed")
  const next = event("next-unresolved-group")
  f.before(next)
  assert.equal(next.input.params._nexus.invocation_id, kb)
  const changed = { ...event("changed-tool"), tool: "workflowy_anchor" }
  f.before(changed)
  assert.notEqual(changed.input.params._nexus.invocation_id, kb)
})
