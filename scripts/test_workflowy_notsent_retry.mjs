// OpenCode 2.2's tool-layer not-sent retry: the actual registered transform over a contract-shaped editor.
// node --test scripts/test_workflowy_notsent_retry.mjs
import assert from "node:assert/strict"
import test from "node:test"
const plugin = await import(process.env.WORKFLOWY_INVOCATION_PLUGIN ?? "../plugins/mcp-fetch-timeout.ts")
const { default: Plugin, NOT_SENT_DELAYS_S } = plugin

const STATE = Symbol.for("opencode-companion.mcp-fetch-timeout")
const originalFetch = globalThis.fetch
const production = [...NOT_SENT_DELAYS_S]
// Exactly what OpenCode 2.2.6 delivered for a refused connection and for two possibly-sent drops (throwaway server).
const REFUSED = 'MCP tool "node" on server "workflowy" failed: ECONNREFUSED: Unable to connect. Is the computer able to access the url?'
const RESET = 'MCP tool "node" on server "workflowy" failed: ECONNRESET: The socket connection was closed unexpectedly. For more information, pass `verbose: true` in the second argument to fetch()'
const toolError = (message) => Object.assign(new Error(message), { _tag: "Tool.Error", name: "Tool.Error" })
const keyed = () => ({ verb: "append_note", params: { node_handle: "abc", text: "same",
  _nexus: { protocol: 1, invocation_id: "nxi1-11111111-2222-4333-8444-555555555555", intent: "invoke" } } })

// Registers the plugin against a fake ctx, then runs its tool transform the way 2.2's promise adapter does.
async function registry(executors) {
  delete globalThis[STATE]
  const transforms = []
  await Plugin.setup({
    tool: { hook: async () => {}, transform: async (callback) => { transforms.push(callback) } },
    mcp: { transform: async (callback) => callback({ list: () => [["workflowy", { type: "remote", url: "http://127.0.0.1:18987/mcp" }]] }) },
  })
  const tools = new Map(Object.entries(executors).map(([id, execute]) => [id, { id, name: id, execute }]))
  const editor = {
    list: () => [...tools.values()],
    update: (id, update) => { const tool = { ...tools.get(id) }; update(tool); tools.set(id, tool) },
  }
  assert.equal(transforms.length, 1)
  transforms[0](editor)
  return tools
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

test.beforeEach(() => { NOT_SENT_DELAYS_S.splice(0, Infinity, ...production.map(() => 0)) })
test.afterEach(() => {
  NOT_SENT_DELAYS_S.splice(0, Infinity, ...production)
  globalThis.fetch = originalFetch
  delete globalThis[STATE]
})

test("the production bound is ten attempts over about 90 seconds", () => {
  assert.equal(production.length + 1, 10)
  assert.equal(production.reduce((a, b) => a + b, 0), 90)
})

test("only workflowy_* executors are wrapped", async () => {
  const workflowy = scripted([{ content: [] }])
  const other = scripted([{ content: [] }])
  const tools = await registry({ workflowy_node: workflowy.execute, other_tool: other.execute, workflowy_extra: other.execute })
  assert.notEqual(tools.get("workflowy_node").execute, workflowy.execute)
  assert.equal(tools.get("other_tool").execute, other.execute)
  assert.equal(tools.get("workflowy_extra").execute, other.execute)
})

test("a proven not-sent call is retried with the same input and its result returned", async () => {
  const done = { content: [{ type: "text", text: "landed once" }] }
  const node = scripted([toolError(REFUSED), toolError(REFUSED), done])
  const tools = await registry({ workflowy_node: node.execute })
  const input = keyed()
  const context = { signal: new AbortController().signal, id: "call_1" }
  assert.equal(await tools.get("workflowy_node").execute(input, context), done)
  assert.equal(node.calls.length, 3)
  for (const call of node.calls) {
    assert.equal(call.input, input)
    assert.equal(call.context, context)
  }
  assert.equal(node.calls[2].input.params._nexus.invocation_id, "nxi1-11111111-2222-4333-8444-555555555555")
})

test("a possibly sent call is never retried and its failure reaches the caller unchanged", async () => {
  for (const message of [
    RESET,
    `MCP tool "node" on server "workflowy" failed: Connection closed: ECONNREFUSED: Unable to connect. Is the computer able to access the url?`,
    `MCP server "workflowy" is not connected: ECONNREFUSED: Unable to connect. Is the computer able to access the url?. Reconnect it from /mcps.`,
    `${REFUSED} (retry)`,
    'MCP tool "node" on server "other" failed: ECONNREFUSED: Unable to connect. Is the computer able to access the url?',
    "Request timed out",
    // OpenCode 2.4.5's final failures for a call that had been sent (core/src/mcp/index.ts MCP.callTool).
    'MCP tool "node" on server "workflowy" lost its reply before it finished. It may already have run, and OpenCode did not repeat it. Check before calling it again.',
    'MCP tool "node" on client "workflowy" lost its reply before it finished. It may already have run, and OpenCode did not repeat it. Check before calling it again.',
    'MCP tool "node" on server "workflowy" was interrupted when the connection was replaced. It may already have run, and OpenCode did not repeat it. Check before calling it again.',
  ]) {
    const failure = toolError(message)
    const node = scripted([failure, { content: [] }])
    const tools = await registry({ workflowy_node: node.execute })
    await assert.rejects(tools.get("workflowy_node").execute(keyed(), { signal: new AbortController().signal }), (error) => error === failure)
    assert.equal(node.calls.length, 1, message)
  }
})

test("the bound is respected: ten attempts, then the refusal reaches the caller", async () => {
  const last = toolError(REFUSED)
  const node = scripted([...production.map(() => toolError(REFUSED)), last])
  const tools = await registry({ workflowy_node: node.execute })
  await assert.rejects(tools.get("workflowy_node").execute(keyed(), { signal: new AbortController().signal }), (error) => error === last)
  assert.equal(node.calls.length, 10)
})

test("an aborted call is not retried", async () => {
  const controller = new AbortController()
  controller.abort()
  const failure = toolError(REFUSED)
  const node = scripted([failure, { content: [] }])
  const tools = await registry({ workflowy_node: node.execute })
  await assert.rejects(tools.get("workflowy_node").execute(keyed(), { signal: controller.signal }), (error) => error === failure)
  assert.equal(node.calls.length, 1)
})

test("a failing editor leaves the registry usable", async () => {
  delete globalThis[STATE]
  let transform
  await Plugin.setup({
    tool: { hook: async () => {}, transform: async (callback) => { transform = callback } },
    mcp: { transform: async () => {} },
  })
  assert.doesNotThrow(() => transform({ list: () => { throw new Error("editor broke") }, update: () => {} }))
})
