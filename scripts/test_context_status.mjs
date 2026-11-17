// No live server or dependencies: exercise the registered tool, not a replica of its policy.
import assert from "node:assert/strict"
import test from "node:test"
import ContextStatusPlugin from "../plugins/context-status.ts"

async function run({ used = 0, model = "gpt-6.1-sol-fast", agent = "mock-agent", parentID, metadata = {}, args = {}, window = 872000, unavailable = false } = {}) {
  const session = { model: { providerID: "mock", id: model }, parentID, metadata, cost: 1.25, tokens: { input: 123 } }
  const before = structuredClone(session)
  let tool
  await ContextStatusPlugin.setup({
    tool: { transform: async (fn) => fn({ add: (definition) => { tool = definition } }) },
    session: {
      get: async () => {
        if (unavailable) throw new Error("fixture session unavailable")
        return { data: session }
      },
      context: async () => ({ data: [
        { type: "assistant", tokens: { input: used }, model: session.model },
        { type: "assistant", tokens: { input: 0 } }, // in-flight message is ignored
      ] }),
    },
    model: { list: async () => ({ data: [{ ...session.model, limit: { context: window, output: 128000 } }] }) },
  })
  const result = await tool.execute(args, { sessionID: "ses_mock", agent })
  assert.deepEqual(session, before, "advice must not mutate session metadata or targets")
  assert.equal(result.content.split("\n")[0], `CONTEXT STATUS — session ses_mock (agent: ${agent})`)
  return { ...result, tool, verdict: result.content.split("\n").find((line) => line.startsWith("verdict: ")) }
}

test("GPT hands off at 65% and lands by 70% of its real window, with no price line", async () => {
  const result = await run({ used: 200000 })
  assert.match(result.verdict, /^verdict: OK:/)
  assert.equal(result.metadata.thresholdTokens, Math.round(872000 * 0.65))
  assert.equal(result.metadata.threshold, 0.65)
  assert.equal(result.metadata.overThreshold, false)
  assert.equal(result.metadata.remainingTokens, 672000)
  assert.deepEqual(Object.keys(result.metadata).sort(), [
    "sessionID", "clock", "agent", "providerID", "modelID", "window", "contextLimit", "outputLimit", "effectiveWindow",
    "windowSource", "usedTokens", "percentUsed", "role", "profile", "threshold", "thresholdSource", "thresholdTokens",
    "overThreshold", "remainingTokens", "headroomToThresholdTokens", "sessionCumulativeTokens", "sessionCost", "warnings",
  ].sort())
  assert.equal("price_line" in result.metadata.profile, false)
  for (const text of [result.content, result.tool.description, JSON.stringify(result.tool.input)]) {
    assert.doesNotMatch(text, /272|price line|cost-target|REVIEW\/JUDGMENT|threshold:0\.50|FIRST\/new dispatch/)
  }
  for (const parentID of [undefined, "ses_parent"]) {
    const target = parentID ? 0.70 : 0.65
    const below = await run({ parentID, used: 300000 })
    assert.match(below.verdict, /^verdict: OK:/)
    const at = await run({ parentID, used: Math.round(872000 * target) })
    assert.equal(at.metadata.threshold, target)
    assert.match(at.verdict, parentID ? /^verdict: LAND:/ : /^verdict: HANDOFF:/)
  }
})

test("each call reports the current New York clock, including midnight and both DST transitions", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-11-17T07:52:00Z") })
  for (const [utc, local] of [
    ["2026-11-17T07:52:00Z", "2026-11-17 02:52:00 EST"],
    ["2026-07-04T00:05:00Z", "2026-07-03 20:05:00 EDT"],
    ["2026-03-08T06:59:59Z", "2026-03-08 01:59:59 EST"],
    ["2026-03-08T07:00:00Z", "2026-03-08 03:00:00 EDT"],
    ["2026-11-01T05:30:00Z", "2026-11-01 01:30:00 EDT"],
    ["2026-11-01T06:30:00Z", "2026-11-01 01:30:00 EST"],
  ]) {
    t.mock.timers.setTime(Date.parse(utc))
    const result = await run()
    assert.deepEqual(result.metadata.clock, { utc: utc.replace("Z", ".000Z"), local, timezone: "America/New_York" })
    assert.equal(result.content.split("\n")[1], `current time: ${local} (America/New_York) · UTC: ${utc.replace("Z", ".000Z")}`)
  }
  const failed = await run({ unavailable: true })
  assert.equal(failed.metadata.clock.local, "2026-11-01 01:30:00 EST")
  assert.match(failed.content, /session.get failed/)
})

test("explicit/stamped targets beat the profile, the argument first", async () => {
  for (const parentID of [undefined, "ses_parent"]) {
    for (const override of [{ args: { threshold: 0.35 } }, { metadata: { context_target: 0.35 } }, { metadata: { context_target: "0.35" } }]) {
      const result = await run({ ...override, parentID, used: 320000 })
      assert.match(result.verdict, parentID ? /^verdict: LAND:/ : /^verdict: HANDOFF:/)
      assert.equal(result.metadata.threshold, 0.35)
    }
    const argWins = await run({ used: 400000, parentID, args: { threshold: 0.50 }, metadata: { context_target: 0.35 } })
    assert.match(argWins.verdict, /^verdict: OK:/)
    assert.equal(argWins.metadata.threshold, 0.50)
    assert.equal(argWins.metadata.thresholdSource, "threshold(arg)")
    assert.equal(argWins.metadata.thresholdTokens, 436000)
    const invalidArgument = await run({ used: 320000, parentID, args: { threshold: 0 }, metadata: { context_target: 0.35 } })
    assert.equal(invalidArgument.metadata.threshold, 0.35)
    assert.match(invalidArgument.metadata.thresholdSource, /metadata.context_target/)
  }
  const invalidOverrides = await run({ used: 320000, args: { threshold: 2 }, metadata: { context_target: "invalid" } })
  assert.equal(invalidOverrides.metadata.threshold, 0.65)
  assert.match(invalidOverrides.verdict, /^verdict: OK:/)
})

test("the target follows the true window", async () => {
  const at = await run({ used: 520000, args: { window_override: 800000 } })
  assert.match(at.verdict, /^verdict: HANDOFF:/)
  assert.equal(at.metadata.thresholdTokens, 520000)
  assert.equal(at.metadata.windowSource, "window_override(arg)")
})

test("other model defaults retain their targets and ordinary advice", async () => {
  for (const model of ["claude-opus-5-5", "claude-opus-5", "claude-fable-5.1", "claude-fable-5-2", "deepseek-v4.1", "gemini-3.8", "glm-5.3", "kimi-k3", "k3.1-pro", "qwen3.8", "unknown-model", "grok-4.7"]) {
    for (const parentID of [undefined, "ses_parent"]) {
      const grok = model.startsWith("grok")
      const window = grok ? 500000 : 1000000
      const target = grok ? 0.9 : parentID ? 0.65 : 0.6
      const below = await run({ model, parentID, window, used: 300000 })
      assert.match(below.verdict, /^verdict: OK:/)
      const at = await run({ model, parentID, window, used: window * target })
      assert.equal(at.metadata.threshold, target)
      assert.match(at.verdict, parentID ? /^verdict: LAND:/ : /^verdict: HANDOFF:/)
      assert.doesNotMatch(at.content, /GPT|272|price line/)
    }
  }
})

test("Conductor targets are separate from primary and worker targets for every family", async () => {
  for (const model of ["gpt-6.1-sol", "claude-opus-5-5", "claude-opus-5", "claude-fable-5.1", "claude-fable-5-2", "claude-haiku-5-5", "deepseek-v4.1", "gemini-3.8", "glm-5.3", "kimi-k3", "k3.1-pro", "qwen3.8", "unknown-model", "grok-4.7"]) {
    const grok = model.startsWith("grok")
    const window = grok ? 500000 : 1000000
    const target = grok ? 0.90 : 0.70
    for (const identity of [{ metadata: { kind: "conductor" } }, { agent: "conductor" }]) {
      const below = await run({ model, window, ...identity, used: window * 0.69 })
      assert.equal(below.metadata.role, "conductor")
      assert.equal(below.metadata.threshold, target)
      assert.match(below.metadata.thresholdSource, /model profile .* — conductor/)
      assert.match(below.verdict, /^verdict: OK:/)
      const at = await run({ model, window, ...identity, used: window * target })
      assert.match(at.verdict, /^verdict: HANDOFF:/)
      assert.equal(at.metadata.profile.conductor, target)
      const stamped = await run({ model, window, ...identity, metadata: { kind: "conductor", context_target: 0.60 } })
      assert.equal(stamped.metadata.threshold, 0.60)
      assert.match(stamped.metadata.thresholdSource, /metadata.context_target/)
      const argument = await run({ model, window, metadata: { kind: "conductor", context_target: 0.60 }, args: { threshold: 0.75 } })
      assert.equal(argument.metadata.threshold, 0.75)
    }
  }
  const primary = await run({ model: "claude-opus-5-5" })
  assert.equal(primary.metadata.role, "primary")
  assert.equal(primary.metadata.threshold, 0.60)
  for (const identity of [{ parentID: "ses_parent" }, { metadata: { kind: "seat" } }, { metadata: { kind: "helper" } }]) {
    const worker = await run({ model: "claude-opus-5-5", agent: "conductor", ...identity })
    assert.equal(worker.metadata.role, "worker")
    assert.equal(worker.metadata.threshold, 0.65)
  }
})
