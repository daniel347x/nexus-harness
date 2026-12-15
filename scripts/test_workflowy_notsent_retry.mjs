// Workflowy deterministic invocation key and typed-only tool-layer not-sent retry tests.
// node --test scripts/test_workflowy_notsent_retry.mjs
import assert from "node:assert/strict"
import test from "node:test"

const plugin = await import(process.env.WORKFLOWY_INVOCATION_PLUGIN ?? "../plugins/mcp-fetch-timeout.ts")
const { default: Plugin, NOT_SENT_DELAYS_S, invocationKey, refusedConnection } = plugin

const production = [...NOT_SENT_DELAYS_S]
const UUID_V4_KEY = /^nxi1-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const TEXT_ONLY_REFUSED =
  'MCP tool "node" on server "workflowy" failed: ECONNREFUSED: Unable to connect. Is the computer able to access the url?'
const TEXT_ONLY_RESET =
  'MCP tool "node" on server "workflowy" failed: ECONNRESET: The socket connection was closed unexpectedly.'

const typedRefused = (code = "ECONNREFUSED", nested = "direct") => {
  if (nested === "cause") return Object.assign(new Error("connect failed"), { cause: Object.assign(new Error("refused"), { code }) })
  if (nested === "error") return Object.assign(new Error("wrapped"), { error: Object.assign(new Error("refused"), { code }) })
  if (nested === "error.cause") {
    return Object.assign(new Error("wrapped"), {
      error: Object.assign(new Error("inner"), { cause: Object.assign(new Error("refused"), { code }) }),
    })
  }
  return Object.assign(new Error("connect failed"), { code })
}

const toolError = (message) => Object.assign(new Error(message), { _tag: "Tool.Error", name: "Tool.Error" })

async function registry(executors) {
  const toolHooks = {}
  const transforms = []
  await Plugin.setup({
    tool: {
      hook: async (name, callback) => { toolHooks[name] = callback },
      transform: async (callback) => { transforms.push(callback) },
    },
  })
  assert.deepEqual(Object.keys(toolHooks), ["execute.before"], "only execute.before may be registered (no execute.after)")
  assert.equal(transforms.length, 1)
  const tools = new Map(Object.entries(executors).map(([id, execute]) => [id, { id, name: id, execute }]))
  const editor = {
    list: () => [...tools.values()],
    update: (id, update) => {
      const tool = { ...tools.get(id) }
      update(tool)
      tools.set(id, tool)
    },
  }
  transforms[0](editor)
  return { tools, before: toolHooks["execute.before"] }
}

function scripted(outcomes) {
  const calls = []
  const execute = async (input, context) => {
    calls.push({ input, context })
    const next = outcomes[Math.min(calls.length - 1, outcomes.length - 1)]
    if (next instanceof Error) throw next
    return next
  }
  return { execute, calls }
}

test.beforeEach(() => {
  NOT_SENT_DELAYS_S.splice(0, Infinity, ...production.map(() => 0))
})
test.afterEach(() => {
  NOT_SENT_DELAYS_S.splice(0, Infinity, ...production)
})

test("the production bound is ten attempts over 90 seconds", () => {
  assert.equal(production.length + 1, 10)
  assert.equal(production.reduce((a, b) => a + b, 0), 90)
})

test("deterministic SHA-256 invocationKey from (sessionID, messageID, id) with no map or global state", async () => {
  const symbolsBefore = Object.getOwnPropertySymbols(globalThis)
  const k1 = invocationKey("ses_a", "msg_1", "call_1")
  const k2 = invocationKey("ses_a", "msg_1", "call_1")
  const k3 = invocationKey("ses_a", "msg_1", "call_2")
  const k4 = invocationKey("ses_b", "msg_1", "call_1")
  assert.match(k1, UUID_V4_KEY)
  assert.equal(k1, k2, "same call identity produces exact same key")
  assert.notEqual(k1, k3, "new call id produces a new key")
  assert.notEqual(k1, k4, "different session produces a new key")
  assert.throws(() => invocationKey("", "msg_1", "call_1"), /requires non-empty/)

  const { before } = await registry({ workflowy_node: async () => ({ content: [] }) })
  const ev1 = { tool: "workflowy_node", sessionID: "ses_a", messageID: "msg_1", id: "call_1", input: { verb: "append_note", params: { node_handle: "x", text: "hi" } } }
  const ev2 = { tool: "workflowy_node", sessionID: "ses_a", messageID: "msg_1", id: "call_1", input: { verb: "append_note", params: { node_handle: "x", text: "hi" } } }
  before(ev1)
  before(ev2)
  assert.deepEqual(ev1.input.params._nexus, { protocol: 1, invocation_id: k1, intent: "invoke" })
  assert.deepEqual(ev2.input.params._nexus, { protocol: 1, invocation_id: k1, intent: "invoke" })

  // Stringified params are spliced cleanly and re-runs do not duplicate _nexus.
  const strEv = { tool: "workflowy_node", sessionID: "ses_a", messageID: "msg_1", id: "call_1", input: { verb: "append_note", params: '{"node_handle":"x"}' } }
  before(strEv)
  assert.deepEqual(JSON.parse(strEv.input.params)._nexus, { protocol: 1, invocation_id: k1, intent: "invoke" })
  before(strEv)
  assert.deepEqual(JSON.parse(strEv.input.params)._nexus, { protocol: 1, invocation_id: k1, intent: "invoke" })

  // Non-workflowy tools stay untouched.
  const otherEv = { tool: "shell", sessionID: "ses_a", messageID: "msg_1", id: "call_1", input: { command: "ls" } }
  before(otherEv)
  assert.equal(otherEv.input.params, undefined)
  assert.deepEqual(Object.getOwnPropertySymbols(globalThis), symbolsBefore, "no globalThis state attached")
})

test("only workflowy_* family executors are wrapped", async () => {
  const workflowy = scripted([{ content: [] }])
  const other = scripted([{ content: [] }])
  const { tools } = await registry({
    workflowy_node: workflowy.execute,
    other_tool: other.execute,
    workflowy_extra: other.execute,
  })
  assert.notEqual(tools.get("workflowy_node").execute, workflowy.execute)
  assert.equal(tools.get("other_tool").execute, other.execute)
  assert.equal(tools.get("workflowy_extra").execute, other.execute)
})

test("typed refused-connection code retries with the exact same deterministic key and returns its result", async () => {
  const done = { content: [{ type: "text", text: "landed once" }] }
  for (const failure of [
    typedRefused("ECONNREFUSED", "direct"),
    typedRefused("ConnectionRefused", "cause"),
    typedRefused("ECONNREFUSED", "error"),
    typedRefused("ConnectionRefused", "error.cause"),
  ]) {
    assert.equal(refusedConnection(failure), true)
    const node = scripted([failure, failure, done])
    const { tools, before } = await registry({ workflowy_node: node.execute })
    const ev = { tool: "workflowy_node", sessionID: "ses_r", messageID: "msg_r", id: "call_r", input: { verb: "append_note", params: { node_handle: "abc", text: "same" } } }
    before(ev)
    const expectedKey = invocationKey("ses_r", "msg_r", "call_r")
    const context = { signal: new AbortController().signal, id: "call_r" }
    assert.equal(await tools.get("workflowy_node").execute(ev.input, context), done)
    assert.equal(node.calls.length, 3)
    for (const call of node.calls) {
      assert.equal(call.input, ev.input)
      assert.equal(call.input.params._nexus.invocation_id, expectedKey)
      assert.equal(call.context, context)
    }
  }
})

test("text-only message words and every other failure are never retried and pass through unchanged", async () => {
  for (const failure of [
    toolError(TEXT_ONLY_REFUSED),
    toolError(TEXT_ONLY_RESET),
    toolError("Request timed out"),
    toolError('MCP tool "node" on server "workflowy" lost its reply before it finished. It may already have run, and OpenCode did not repeat it.'),
    Object.assign(new Error("reset"), { code: "ECONNRESET" }),
    Object.assign(new Error("timeout"), { code: "ETIMEDOUT" }),
    new TypeError("fetch failed"),
  ]) {
    assert.equal(refusedConnection(failure), false)
    const node = scripted([failure, { content: [] }])
    const { tools, before } = await registry({ workflowy_node: node.execute })
    const ev = { tool: "workflowy_node", sessionID: "ses_1", messageID: "msg_1", id: "call_1", input: { verb: "append_note", params: { text: "x" } } }
    before(ev)
    await assert.rejects(
      tools.get("workflowy_node").execute(ev.input, { signal: new AbortController().signal }),
      (error) => error === failure,
    )
    assert.equal(node.calls.length, 1, failure.message)
  }
})

test("the retry bound is respected: ten attempts, then the refusal reaches the caller unchanged", async () => {
  const last = typedRefused("ECONNREFUSED", "direct")
  const node = scripted([...production.map(() => typedRefused("ECONNREFUSED", "direct")), last])
  const { tools, before } = await registry({ workflowy_node: node.execute })
  const ev = { tool: "workflowy_node", sessionID: "ses_1", messageID: "msg_1", id: "call_1", input: { verb: "append_note", params: { text: "x" } } }
  before(ev)
  await assert.rejects(
    tools.get("workflowy_node").execute(ev.input, { signal: new AbortController().signal }),
    (error) => error === last,
  )
  assert.equal(node.calls.length, 10)
})

test("an aborted call is not retried", async () => {
  const controller = new AbortController()
  controller.abort()
  const failure = typedRefused("ECONNREFUSED", "direct")
  const node = scripted([failure, { content: [] }])
  const { tools, before } = await registry({ workflowy_node: node.execute })
  const ev = { tool: "workflowy_node", sessionID: "ses_1", messageID: "msg_1", id: "call_1", input: { verb: "append_note", params: { text: "x" } } }
  before(ev)
  await assert.rejects(
    tools.get("workflowy_node").execute(ev.input, { signal: controller.signal }),
    (error) => error === failure,
  )
  assert.equal(node.calls.length, 1)
})

test("missing ctx.tool.transform refuses plugin load by name and editor errors propagate loudly", async () => {
  await assert.rejects(
    () => Plugin.setup({ tool: { hook: async () => {} } }),
    /ctx\.tool\.transform is required/,
  )
  let transform
  await Plugin.setup({
    tool: {
      hook: async () => {},
      transform: async (callback) => { transform = callback },
    },
  })
  assert.throws(
    () => transform({ list: () => { throw new Error("editor broke") }, update: () => {} }),
    /editor broke/,
  )
})
