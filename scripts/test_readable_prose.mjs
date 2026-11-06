import test from "node:test"
import assert from "node:assert/strict"
import { readFile } from "node:fs/promises"

const source = await readFile(new URL("../plugins/readable-prose.ts", import.meta.url), "utf8")
// This plugin deliberately uses JavaScript syntax only, with JSDoc for its hook.
const module = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"))
const { applyReadableProse, applyGptVerbosity, READABLE_PROSE_RULE } = module

test("adds one system part without mutating baseline, history, tools or options", () => {
  const part = Object.freeze({ type: "text", text: "original instructions", cache: { type: "ephemeral" } })
  const baseline = Object.freeze([part])
  const messages = Object.freeze([{ role: "assistant", content: [{ type: "tool-call", input: { search: "oldglued text", id: "hash123" } }] }])
  const options = Object.freeze({ textVerbosity: "low", reasoningEffort: "xhigh" })
  const tools = Object.freeze({ workflowy_node: { input: { type: "object" } } })
  const event = { model: { providerID: "openai", id: "gpt-6.1-sol-fast", variant: "xhigh" }, system: baseline, messages, options, tools }
  applyReadableProse(event)
  assert.notEqual(event.system, baseline)
  assert.equal(event.system[0], part)
  assert.deepEqual(event.system[1], { type: "text", text: READABLE_PROSE_RULE })
  assert.equal(baseline.length, 1)
  assert.equal(event.messages, messages)
  assert.equal(event.options, options)
  assert.equal(event.tools, tools)
  const once = event.system
  applyReadableProse(event)
  assert.equal(event.system, once)
})

test("is scoped to GPT on OpenAI, not DeepSeek, Claude or other providers", () => {
  for (const model of [
    { providerID: "openrouter", id: "openai/gpt-6.1-sol" },
    { providerID: "openrouter", id: "deepseek/deepseek-v4.1-flash-1017" },
    { providerID: "anthropic", id: "claude-opus-5-5" },
    { providerID: "openai", id: "not-a-gpt-model" },
  ]) {
    const system = []
    const event = { model, system }
    applyReadableProse(event)
    applyGptVerbosity(event)
    assert.equal(event.system, system)
    assert.equal(event.system.length, 0)
  }
})

test("medium verbosity replaces only that option on GPT primary requests", () => {
  for (const textVerbosity of [undefined, "low", "medium", "high"]) {
    const options = Object.freeze({ maxTokens: 128000, reasoningEffort: "xhigh", textVerbosity })
    const messages = Object.freeze([])
    const tools = Object.freeze({ workflowy_node: {} })
    const system = Object.freeze([])
    const event = { model: { providerID: "openai", id: "gpt-6.1-sol-fast" }, options, messages, tools, system }
    applyGptVerbosity(event)
    assert.equal(event.options.textVerbosity, "medium")
    assert.equal(event.options.reasoningEffort, "xhigh")
    assert.equal(event.options.maxTokens, 128000)
    assert.equal(options.textVerbosity, textVerbosity)
    assert.equal(event.messages, messages)
    assert.equal(event.tools, tools)
    assert.equal(event.system, system)
    const once = event.options
    applyGptVerbosity(event)
    assert.equal(event.options, once)
  }
})

test("only public primary context hooks are registered, never an HTTP or execution hook", async () => {
  const calls = []
  await module.default.setup({ session: { hook: async (...args) => calls.push(args) } })
  assert.equal(calls.length, 2)
  for (const call of calls) {
    assert.equal(call[0], "context")
    assert.deepEqual(call[2], { providerID: "openai" })
  }
  assert.equal(calls[0][1], applyReadableProse)
  assert.equal(calls[1][1], applyGptVerbosity)
  assert.match(READABLE_PROSE_RULE, /YAML or JSON strings/)
  assert.match(READABLE_PROSE_RULE, /exact search or match strings byte for byte/)
  assert.match(READABLE_PROSE_RULE, /A full replacement note is new output/)
  assert.match(READABLE_PROSE_RULE, /When carrying old facts forward, restate them with normal spacing/)
  assert.match(READABLE_PROSE_RULE, /does not authorize edits to other existing records/)
  assert.doesNotMatch(source, /http\.response|http\.request|ReadableStream|TransformStream|fetch\(/)
})
