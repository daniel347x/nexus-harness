import test from "node:test"
import assert from "node:assert/strict"
import { readFile } from "node:fs/promises"

const source = await readFile(new URL("../plugins/readable-prose.ts", import.meta.url), "utf8")
// This plugin deliberately uses JavaScript syntax only, with JSDoc for its hook.
const module = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"))
const { applyReadableProse, applyGptVerbosity, READABLE_PROSE_RULE, READABLE_PROSE_REMINDER } = module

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

test("inserts the exact late user reminder before the latest user turn without editing history", () => {
  const frozen = (role, content) => Object.freeze({ role, content: Object.freeze(content.map(Object.freeze)) })
  const earlier = frozen("user", [{ type: "text", text: "Earlier task" }])
  const task = frozen("user", [{ type: "text", text: "Make the complete state write" }])
  const call = frozen("assistant", [{ type: "tool-call", input: Object.freeze({ search: "oldglued text", id: "hash123" }) }])
  const result = frozen("tool", [{ type: "tool-result", output: "Exact old bytes" }])
  const messages = Object.freeze([earlier, call, result, task, call, result])
  const before = JSON.stringify(messages)
  const tools = Object.freeze({ workflowy_node: {} })
  const options = Object.freeze({ reasoningEffort: "xhigh" })
  const event = { model: { providerID: "openai", id: "gpt-6.1-sol" }, system: Object.freeze([]), messages, tools, options }
  applyReadableProse(event)
  assert.equal(JSON.stringify(messages), before)
  assert.equal(messages.length, 6)
  assert.deepEqual(event.messages[3], { role: "user", content: [{ type: "text", text: READABLE_PROSE_REMINDER }] })
  assert.deepEqual(event.messages.filter((_, index) => index !== 3), messages)
  for (let index = 0; index < messages.length; index++) {
    assert.equal(event.messages[index < 3 ? index : index + 1], messages[index])
  }
  assert.equal(event.messages[5], call)
  assert.equal(event.messages[6], result)
  assert.equal(event.tools, tools)
  assert.equal(event.options, options)
  const onceSystem = event.system, onceMessages = event.messages
  applyReadableProse(event)
  assert.equal(event.system, onceSystem)
  assert.equal(event.messages, onceMessages)
  assert.equal(READABLE_PROSE_REMINDER, "WORD BOUNDARY AUDIT for the next write: human-language values are prose, not compact identifiers. Put an ASCII space between every pair of prose words and before numbers and citations. Inspect uninterrupted letter runs longer than 20 characters and split fused prose, including copied old facts. Preserve real technical atoms and exact match strings. Make the requested complete write; do not output this audit.")
})

test("an existing system rule does not prevent adding the missing late reminder", () => {
  const system = Object.freeze([{ type: "text", text: READABLE_PROSE_RULE }])
  const task = Object.freeze({ role: "user", content: Object.freeze([{ type: "text", text: "Write" }]) })
  const messages = Object.freeze([task])
  const event = { model: { providerID: "openai", id: "gpt-6.1-sol" }, system, messages }
  applyReadableProse(event)
  assert.equal(event.system, system)
  assert.equal(event.messages.length, 2)
  assert.equal(event.messages[0].content[0].text, READABLE_PROSE_REMINDER)
  assert.equal(event.messages[1], task)
  const once = event.messages
  applyReadableProse(event)
  assert.equal(event.messages, once)
})

test("no user turn means no invented user task or reminder", () => {
  for (const messages of [undefined, Object.freeze([]), Object.freeze([{ role: "tool", content: [] }])]) {
    const event = { model: { providerID: "openai", id: "gpt-6.1-sol" }, system: [], messages }
    applyReadableProse(event)
    assert.equal(event.messages, messages)
  }
})

test("is scoped to GPT on OpenAI, not DeepSeek, Claude or other providers", () => {
  for (const model of [
    { providerID: "openrouter", id: "openai/gpt-6.1-sol" },
    { providerID: "openrouter", id: "deepseek/deepseek-v4.1-flash-1017" },
    { providerID: "anthropic", id: "claude-opus-5-5" },
    { providerID: "openai", id: "not-a-gpt-model" },
  ]) {
    const system = []
    const messages = Object.freeze([{ role: "user", content: [{ type: "text", text: "Write" }] }])
    const event = { model, system, messages }
    applyReadableProse(event)
    applyGptVerbosity(event)
    assert.equal(event.system, system)
    assert.equal(event.system.length, 0)
    assert.equal(event.messages, messages)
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
  assert.match(READABLE_PROSE_RULE, /a full replacement note is all new output/)
  assert.match(READABLE_PROSE_RULE, /When carrying old facts forward, restate them with normal spacing/)
  assert.match(READABLE_PROSE_RULE, /authorizes no edits to other existing records/)
  assert.match(READABLE_PROSE_RULE, /WORD SPACING IS REQUIRED/)
  assert.match(READABLE_PROSE_RULE, /WORD BOUNDARY AUDIT/)
  assert.match(READABLE_PROSE_RULE, /not a request for extra output, a read-only reply or a shorter note/)
  assert.doesNotMatch(source, /http\.response|http\.request|ReadableStream|TransformStream|fetch\(/)
})

test("decides GPT membership from providerID plus typed model/catalog family, not id prefix", async () => {
  await module.default.setup({
    session: { hook: async () => {} },
    model: {
      list: async () => ({
        data: [
          { providerID: "openai", id: "sol-renamed-next", family: "gpt-sol" },
          { providerID: "openai", id: "gpt-image-2", family: "gpt-image" },
          { providerID: "openai", id: "o3", family: "o" },
        ],
      }),
    },
  })
  const renamed = { model: { providerID: "openai", id: "sol-renamed-next" }, system: [], messages: [], options: {} }
  applyReadableProse(renamed)
  applyGptVerbosity(renamed)
  assert.equal(renamed.system.length, 1)
  assert.equal(renamed.options.textVerbosity, "medium")

  const directFamily = { model: { providerID: "openai", id: "daybreak-blue", family: "gpt" }, system: [], messages: [], options: {} }
  applyReadableProse(directFamily)
  applyGptVerbosity(directFamily)
  assert.equal(directFamily.system.length, 1)
  assert.equal(directFamily.options.textVerbosity, "medium")

  for (const model of [
    { providerID: "openai", id: "gpt-image-2" },
    { providerID: "openai", id: "o3" },
    { providerID: "openai", id: "gpt-custom-audio", family: "gpt-audio" },
  ]) {
    const event = { model, system: [], messages: [], options: {} }
    applyReadableProse(event)
    applyGptVerbosity(event)
    assert.equal(event.system.length, 0)
    assert.equal(event.options.textVerbosity, undefined)
  }
})
