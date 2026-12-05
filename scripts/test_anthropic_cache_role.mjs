import test from "node:test"
import assert from "node:assert/strict"
import { readFile } from "node:fs/promises"

const source = await readFile(new URL("../plugins/anthropic-cache-role.ts", import.meta.url), "utf8")
const mod = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"))
const { applyAnthropicCacheRole, proxyRoute, PROXY_AGENT_HEADER } = mod

test("stamps x-oc-agent only on local-proxy Anthropic requests", () => {
  const event = {
    model: { providerID: "anthropic", id: "claude-opus-5-5" },
    baseURL: "http://127.0.0.1:4097/v1",
    agent: "conductor",
    headers: {},
  }
  applyAnthropicCacheRole(event)
  assert.equal(event.headers[PROXY_AGENT_HEADER], "conductor")

  for (const skip of [
    { model: { providerID: "anthropic", id: "claude-opus-5-5" }, baseURL: "https://api.anthropic.com/v1", agent: "manager", headers: {} },
    { model: { providerID: "openai", id: "gpt-6.1-sol" }, baseURL: "http://127.0.0.1:4097/openai/v1", agent: "manager", headers: {} },
    { model: { providerID: "anthropic", id: "claude-opus-5-5" }, baseURL: "http://127.0.0.1:4097/v1", agent: "", headers: {} },
  ]) {
    applyAnthropicCacheRole(skip)
    assert.equal(skip.headers[PROXY_AGENT_HEADER], undefined)
  }
})

test("registers only the metadata-only model.request hook for anthropic", async () => {
  const calls = []
  await mod.default.setup({ session: { hook: async (...args) => calls.push(args) } })
  assert.equal(calls.length, 1)
  assert.equal(calls[0][0], "model.request")
  assert.equal(calls[0][1], applyAnthropicCacheRole)
  assert.deepEqual(calls[0][2], { providerID: "anthropic" })
  assert.equal(proxyRoute("http://localhost:4097/v1"), true)
  assert.equal(proxyRoute("https://api.anthropic.com/v1"), false)
})
