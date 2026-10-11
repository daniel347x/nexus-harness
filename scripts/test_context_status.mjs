// No live server or dependencies: exercise the registered tool, not a replica of its policy.
import assert from "node:assert/strict"
import test from "node:test"
import ContextStatusPlugin from "../plugins/context-status.ts"

async function run({ used = 0, model = "gpt-6.1-sol-fast", parentID, metadata = {}, args = {}, window = 872000 } = {}) {
  const session = { model: { providerID: "mock", id: model }, parentID, metadata, cost: 1.25, tokens: { input: 123 } }
  const before = structuredClone(session)
  let tool
  await ContextStatusPlugin.setup({
    tool: { transform: async (fn) => fn({ add: (definition) => { tool = definition } }) },
    session: {
      get: async () => ({ data: session }),
      context: async () => ({ data: [
        { type: "assistant", tokens: { input: used }, model: session.model },
        { type: "assistant", tokens: { input: 0 } }, // in-flight message is ignored
      ] }),
    },
    model: { list: async () => ({ data: [{ ...session.model, limit: { context: window, output: 128000 } }] }) },
  })
  const result = await tool.execute(args, { sessionID: "ses_mock", agent: "mock-agent" })
  assert.deepEqual(session, before, "advice must not mutate session metadata or targets")
  assert.equal(result.content.split("\n")[0], "CONTEXT STATUS — session ses_mock (agent: mock-agent)")
  return { ...result, tool, verdict: result.content.split("\n").find((line) => line.startsWith("verdict: ")) }
}

test("default GPT below target stays OK with original machine metadata", async () => {
  const result = await run({ used: 200000 })
  assert.match(result.verdict, /^verdict: OK:/)
  assert.equal(result.metadata.thresholdTokens, 270000)
  assert.equal(result.metadata.threshold, 270000 / 872000)
  assert.equal(result.metadata.overThreshold, false)
  assert.equal(result.metadata.headroomToThresholdTokens, 70000)
  assert.equal(result.metadata.remainingTokens, 672000)
  assert.deepEqual(Object.keys(result.metadata).sort(), [
    "sessionID", "agent", "providerID", "modelID", "window", "contextLimit", "outputLimit", "effectiveWindow",
    "windowSource", "usedTokens", "percentUsed", "role", "profile", "threshold", "thresholdSource", "thresholdTokens",
    "overThreshold", "remainingTokens", "headroomToThresholdTokens", "sessionCumulativeTokens", "sessionCost", "warnings",
  ].sort())
  assert.match(result.content, /272K full-call price step/)
  assert.match(result.tool.description, /FIRST\/new dispatch/)
  assert.match(result.tool.description, /threshold:0\.50/)
})

test("crossed GPT default targets ask for judgment, including first useful dispatch", async () => {
  for (const role of [{}, { parentID: "ses_parent" }, { metadata: { kind: "seat" } }, { metadata: { kind: "helper" } }]) {
    const worker = Boolean(role.parentID || role.metadata)
    for (const used of [worker ? 305000 : 270000, 400000, 435999]) {
      const result = await run({ ...role, used })
      assert.match(result.verdict, /^verdict: REVIEW\/JUDGMENT:/)
      assert.doesNotMatch(result.verdict, /LAND:|HANDOFF:|Take on no new work/)
      assert.match(result.verdict, /reasonable useful work is already done/)
      assert.match(result.verdict, /initialization.*little\/no useful work/)
      assert.match(result.verdict, /roughly 50%.*FIRST\/new dispatch/)
      assert.match(result.verdict, /context_status\(threshold:0\.50\).*subsequent calls/)
      assert.match(result.verdict, worker ? /consider landing for savings/ : /consider handoff for savings/)
      assert.equal(result.metadata.thresholdTokens, worker ? 305000 : 270000)
      assert.equal(result.metadata.overThreshold, true)
      assert.equal(result.metadata.headroomToThresholdTokens, 0)
    }
  }
})

test("GPT at or above 50% returns ordinary role-specific advice", async () => {
  for (const parentID of [undefined, "ses_parent"]) {
    for (const used of [436000, 500000]) {
      const result = await run({ used, parentID })
      assert.match(result.verdict, parentID ? /^verdict: LAND:/ : /^verdict: HANDOFF:/)
      assert.doesNotMatch(result.verdict, /REVIEW\/JUDGMENT|FIRST\/new dispatch/)
    }
  }
})

test("explicit/stamped GPT targets preserve advice and argument precedence", async () => {
  for (const parentID of [undefined, "ses_parent"]) {
    for (const override of [{ args: { threshold: 0.35 } }, { metadata: { context_target: 0.35 } }, { metadata: { context_target: "0.35" } }]) {
      const result = await run({ ...override, parentID, used: 320000 })
      assert.match(result.verdict, parentID ? /^verdict: LAND:/ : /^verdict: HANDOFF:/)
      assert.equal(result.metadata.threshold, 0.35)
      assert.doesNotMatch(result.verdict, /REVIEW\/JUDGMENT|FIRST\/new dispatch/)
    }
    const extended = await run({ used: 400000, parentID, args: { threshold: 0.50 }, metadata: { context_target: 0.35 } })
    assert.match(extended.verdict, /^verdict: OK:/)
    assert.equal(extended.metadata.threshold, 0.50)
    assert.equal(extended.metadata.thresholdSource, "threshold(arg)")
    assert.equal(extended.metadata.thresholdTokens, 436000)
    const atExtension = await run({ used: 436000, parentID, args: { threshold: 0.50 } })
    assert.match(atExtension.verdict, parentID ? /^verdict: LAND:/ : /^verdict: HANDOFF:/)
    const invalidArgument = await run({ used: 320000, parentID, args: { threshold: 0 }, metadata: { context_target: 0.35 } })
    assert.equal(invalidArgument.metadata.threshold, 0.35)
    assert.match(invalidArgument.metadata.thresholdSource, /metadata.context_target/)
  }
  const invalidOverrides = await run({ used: 320000, args: { threshold: 2 }, metadata: { context_target: "invalid" } })
  assert.match(invalidOverrides.verdict, /^verdict: REVIEW\/JUDGMENT:/)
})

test("GPT discretionary boundary follows the true window, not fixed tokens", async () => {
  const below = await run({ used: 399999, args: { window_override: 800000 } })
  assert.match(below.verdict, /^verdict: REVIEW\/JUDGMENT:/)
  assert.equal(below.metadata.thresholdTokens, 270000)
  const at = await run({ used: 400000, args: { window_override: 800000 } })
  assert.match(at.verdict, /^verdict: HANDOFF:/)
  assert.equal(at.metadata.windowSource, "window_override(arg)")
})

test("other model defaults retain their targets and ordinary advice", async () => {
  for (const model of ["claude-opus-5-5", "claude-opus-5", "claude-fable-5.1", "deepseek-v4.1", "gemini-3.8", "glm-5.3", "kimi-k3", "qwen3.8", "unknown-model", "grok-4.7"]) {
    for (const parentID of [undefined, "ses_parent"]) {
      const grok = model.startsWith("grok")
      const window = grok ? 500000 : 1000000
      const target = grok ? 0.9 : parentID ? 0.65 : 0.55
      const below = await run({ model, parentID, window, used: 300000 })
      assert.match(below.verdict, /^verdict: OK:/)
      const at = await run({ model, parentID, window, used: window * target })
      assert.equal(at.metadata.threshold, target)
      assert.match(at.verdict, parentID ? /^verdict: LAND:/ : /^verdict: HANDOFF:/)
      assert.doesNotMatch(at.content, /GPT|FIRST\/new dispatch/)
    }
  }
})
