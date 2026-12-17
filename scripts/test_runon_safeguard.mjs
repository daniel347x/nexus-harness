// Targeted Effect-native runon-safeguard tests. No live provider, host, daemon, or Workflowy writes.
// node --test scripts/test_runon_safeguard.mjs
import assert from "node:assert/strict"
import test from "node:test"
import { execFileSync } from "node:child_process"
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs"
import { registerHooks } from "node:module"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const SCRIPTS_DIR = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(SCRIPTS_DIR, "..")

// Minimal test-only Effect 4.1.0 & @opencode/plugin runtime harness (shadows no repository module).
const effectSource = `
export class FiberInterrupted extends Error {
  constructor() { super("interrupted"); this.name = "FiberInterrupted" }
}
function make(run) {
  return {
    _eff: true,
    run,
    pipe(...fns) { return fns.reduce((acc, fn) => fn(acc), this) },
    *[Symbol.iterator]() { return yield this },
  }
}
export const Effect = {
  void: make(() => Promise.resolve(undefined)),
  sync: (fn) => make(() => Promise.resolve().then(fn)),
  succeed: (v) => make(() => Promise.resolve(v)),
  fail: (e) => make(() => Promise.reject(e)),
  promise: (fn) => make(() => Promise.resolve().then(fn)),
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) => new Promise((resolve, reject) => {
    if (rt.signal?.aborted && !rt.uninterruptible) { reject(new FiberInterrupted()); return }
    const onAbort = () => { if (!rt.uninterruptible) reject(new FiberInterrupted()) }
    rt.signal?.addEventListener("abort", onAbort, { once: true })
    Promise.resolve().then(() => fn(rt.signal)).then(
      (val) => { rt.signal?.removeEventListener("abort", onAbort); resolve(val) },
      (err) => {
        rt.signal?.removeEventListener("abort", onAbort)
        if (err instanceof FiberInterrupted || (rt.signal?.aborted && !rt.uninterruptible)) {
          reject(new FiberInterrupted())
          return
        }
        reject(onErr ? onErr(err) : err)
      },
    )
  })),
  catch: (onError) => (eff) => make(async (rt) => {
    try {
      return await eff.run(rt)
    } catch (err) {
      if (err instanceof FiberInterrupted || (rt.signal?.aborted && !rt.uninterruptible)) throw err
      const recovery = onError(err)
      return recovery && recovery._eff ? await recovery.run(rt) : recovery
    }
  }),
  uninterruptible: (eff) => make((rt) => eff.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })),
  callback: (register) => make((rt) => new Promise((resolve, reject) => {
    let done = false
    const finish = (eff) => {
      if (done) return
      done = true
      rt.signal?.removeEventListener("abort", onAbort)
      eff.run(rt).then(resolve, reject)
    }
    const onAbort = () => {
      if (done) return
      done = true
      reject(new FiberInterrupted())
    }
    if (rt.signal?.aborted) { onAbort(); return }
    rt.signal?.addEventListener("abort", onAbort, { once: true })
    register(finish)
  })),
  acquireRelease: (acquire, release) => make(async (rt) => {
    const resource = await acquire.run({ ...rt, signal: new AbortController().signal, uninterruptible: true })
    rt.finalizers.push(() => release(resource).run({ ...rt, signal: new AbortController().signal, finalizers: [], uninterruptible: true }))
    return resource
  }),
  scoped: (eff) => make(async (rt) => {
    const finalizers = []
    try {
      return await eff.run({ ...rt, finalizers })
    } finally {
      for (let i = finalizers.length - 1; i >= 0; i--) {
        await finalizers[i]()
      }
    }
  }),
  gen: (fn) => make(async (rt) => {
    const gen = fn()
    let step = gen.next()
    while (!step.done) {
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      const yielded = step.value
      if (!yielded || !yielded._eff) throw new TypeError("Effect.gen yielded a non-Effect value")
      const val = await yielded.run(rt)
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      step = gen.next(val)
    }
    return step.value
  }),
  runPromise: (eff, opts = {}) => eff.run({ signal: opts.signal ?? new AbortController().signal, finalizers: [] }),
}
`

const pluginEffectSource = `
export const Tool = {
  Error: class ToolError extends Error {
    constructor({ message, error } = {}) {
      super(message)
      this._tag = "Tool.Error"
      this.name = "Tool.Error"
      this.error = error
    }
  },
}
`

const adapterSource = `
import { Effect } from "effect"
export function fromPromise(plugin) {
  return {
    id: plugin.id,
    effect: (ctx) => Effect.acquireRelease(
      Effect.promise(() => Promise.resolve(plugin.setup(ctx))),
      (cleanup) => typeof cleanup === "function" ? Effect.promise(() => Promise.resolve(cleanup())) : Effect.void,
    ),
  }
}
`

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "effect") return { shortCircuit: true, url: "virtual:effect" }
    if (specifier === "@opencode/plugin/effect") return { shortCircuit: true, url: "virtual:plugin-effect" }
    if (specifier === "@opencode/plugin/promise/adapter") return { shortCircuit: true, url: "virtual:plugin-adapter" }
    return nextResolve(specifier, context)
  },
  load(url, context, nextLoad) {
    if (url === "virtual:effect") return { shortCircuit: true, format: "module", source: effectSource }
    if (url === "virtual:plugin-effect") return { shortCircuit: true, format: "module", source: pluginEffectSource }
    if (url === "virtual:plugin-adapter") return { shortCircuit: true, format: "module", source: adapterSource }
    return nextLoad(url, context)
  },
})

// Stage an isolated tmp bound view with a real .published-source.json for fail-closed source-context.ts.
const STAGE_ROOT = realpathSync(mkdtempSync(join(tmpdir(), "runon-safeguard-test-")))
test.after(() => {
  rmSync(STAGE_ROOT, { recursive: true, force: true })
})
mkdirSync(join(STAGE_ROOT, "plugins"), { recursive: true })
mkdirSync(join(STAGE_ROOT, "config"), { recursive: true })
for (const entry of readdirSync(join(REPO_ROOT, "plugins"), { withFileTypes: true })) {
  if (entry.isFile()) copyFileSync(join(REPO_ROOT, "plugins", entry.name), join(STAGE_ROOT, "plugins", entry.name))
}
for (const entry of readdirSync(join(REPO_ROOT, "config"), { withFileTypes: true })) {
  if (entry.isFile()) copyFileSync(join(REPO_ROOT, "config", entry.name), join(STAGE_ROOT, "config", entry.name))
}
symlinkSync(join(REPO_ROOT, "scripts"), join(STAGE_ROOT, "scripts"))
writeFileSync(
  join(STAGE_ROOT, ".published-source.json"),
  JSON.stringify({
    schema: 1,
    repository: "opencode-companion",
    remote: "origin",
    branch: "main",
    commit: "a".repeat(40),
    tree: "b".repeat(40),
    root: STAGE_ROOT,
    checkout: REPO_ROOT,
    mode: "published",
  }) + "\n",
  "utf8",
)

const { Effect } = await import("effect")
const {
  default: Plugin,
  TAP_ENABLED,
  CLEANUP_ENABLED,
  CLEANUP_MODEL,
  CLEANUP_INSTRUCTION,
  REPAIR_BOUND_MS,
  selectWrite,
  localPath,
  vocabularyPath,
  shortJoinsOnly,
  aggregateRepairStatus,
  alertArgs,
  proxyOpenAIResponsesUrl,
  cleanupPrompt,
  cleanupText,
  setupSafeguard,
} = await import(join(STAGE_ROOT, "plugins", "runon-safeguard.ts"))

const input = (verb, params) => ({ verb, params })
const makeEvent = (value, tool = "workflowy_node") => ({
  tool,
  input: value,
  sessionID: "ses_hook_test",
  messageID: "msg_one",
  id: "call_one",
  agent: "quick-sol61-fast-max",
})
const tick = () => new Promise((resolve) => setImmediate(resolve))
const original = "The scheduleddesktop check is stilltoverify."
const fixed = "The scheduled desktop check is still to verify."
const spacesOnly = (before, after) => typeof after === "string" && after.replaceAll(" ", "") === before.replaceAll(" ", "")

async function fixture(options = {}) {
  const toolHooks = {}
  const sessionHooks = {}
  const alerts = []
  const calls = []
  const warnings = []
  const gated = []
  const contextCalls = []
  const defaultMessages = [{ id: "msg_one", type: "assistant", model: { providerID: "openai", id: "gpt-6.1-sol-fast" } }]
  const ctx = options.ctx ?? {
    session: {
      hook: (name, callback) => Effect.sync(() => { sessionHooks[name] = callback }),
      context: (req) => Effect.sync(() => {
        contextCalls.push(req)
        return options.messages !== undefined ? options.messages : defaultMessages
      }),
    },
    tool: {
      hook: (name, callback) => Effect.sync(() => { toolHooks[name] = callback }),
    },
    integration: options.integration,
  }
  const generate = options.generate === null
    ? undefined
    : async (prompt, signal, sessionID) => {
        calls.push({ prompt, signal, sessionID })
        return options.generate ? options.generate(prompt, signal, sessionID) : { text: fixed }
      }
  const asTestEffect = (fn) => (...args) =>
    Effect.tryPromise({ try: () => Promise.resolve(fn(...args)), catch: (err) => err })
  const bridge = options.bridge
    ? asTestEffect(options.bridge)
    : (request) =>
        Effect.sync(() =>
          "full" in request
            ? (gated.push(request.full), {
                results: request.full.map(([before, after]) =>
                  spacesOnly(before, after) ? { valid: true, text: after } : { valid: false, text: before }),
              })
            : {
                results: request.texts.map((text) => ({
                  triggered: text.includes("scheduleddesktop"),
                  glue: options.glue ?? true,
                  excerpt: text,
                })),
              },
        )
  const alertContexts = []
  const alert = options.alert
    ? asTestEffect(options.alert)
    : (payload, context) => Effect.sync(() => { alerts.push(payload); alertContexts.push(context) })
  await Effect.runPromise(
    setupSafeguard(ctx, {
      cleanup: false,
      ...options,
      bridge,
      alert,
      warn: (message) => warnings.push(message),
      generate,
    }),
  )
  const runBefore = (ev, opts) => Effect.runPromise(toolHooks["execute.before"](ev), opts)
  return { before: runBefore, toolHooks, sessionHooks, alerts, alertContexts, calls, warnings, gated, contextCalls, ctx }
}

test("Effect-native default export; tracked vocabulary path; no setup or legacy caches", () => {
  assert.equal(TAP_ENABLED, true)
  assert.equal(CLEANUP_ENABLED, true)
  assert.equal(REPAIR_BOUND_MS, 900_000)
  assert.equal(Plugin.id, "opencode-companion.runon-safeguard")
  assert.equal(Plugin.effect, setupSafeguard)
  assert.equal(Plugin.setup, undefined)
  assert.equal(vocabularyPath(), join(STAGE_ROOT, "config/runon-vocabulary.json"))
  assert.equal(proxyOpenAIResponsesUrl(), "http://127.0.0.1:4097/openai/v1/responses")
})

test("selector covers capture, recursive stringified ETCH, stringified params and qualified aliases", async () => {
  const capture = input("anchor.point.capture", JSON.stringify({ parent_uuid: "parent", content: "Body", name: "Title", tags: ["exact-tag"] }))
  const selected = await selectWrite("workflowy_anchor", capture)
  assert.deepEqual(selected.fields.map((x) => x.path), ["name", "content"])
  assert.deepEqual(JSON.parse(selected.apply(["New title", "New body"]).params), {
    parent_uuid: "parent",
    name: "New title",
    content: "New body",
    tags: ["exact-tag"],
  })
  assert.equal(JSON.parse(capture.params).name, "Title", "never mutate saved raw input")
  const value = input("etch", {
    parent_id: "parent",
    nodes: JSON.stringify([{ name: "Top", note: "Body", children: [{ name: "Child", note: "Child body" }] }]) + "}",
  })
  const forest = await selectWrite("workflowy_node", value)
  assert.deepEqual(forest.fields.map((x) => x.path), ["nodes[0].name", "nodes[0].note", "nodes[0].children[0].name", "nodes[0].children[0].note"])
  assert.equal(forest.apply(["A", "B", "C", "D"]).params.nodes[0].children[0].note, "D")
})

test("edit selector changes only replacement aliases, never searches or separators or invocation identity", async () => {
  const value = input("edit.node", {
    node_id: "target",
    name: "Title",
    note: "Whole",
    note_search: "EXACT",
    note_replace: "Replacement",
    note_edits: JSON.stringify([{ oldText: "OLD", newText: "New", replace: "New", replace_all: false }, { search: "Remove" }]),
    _nexus: { invocation_id: "key" },
  })
  const selected = await selectWrite("workflowy_node", value)
  assert.deepEqual(selected.fields.map((x) => x.path), ["name", "note", "note_replace", "note_edits[0].replace"])
  const after = selected.apply(["A", "B", "C", "D"]).params
  assert.equal(after.note_search, "EXACT")
  assert.equal(after.note_edits[0].oldText, "OLD")
  assert.equal(after.note_edits[0].replace, "D")
  assert.equal(after.note_edits[0].newText, "D")
  assert.equal(after.note_edits[1].search, "Remove")
  assert.deepEqual(after._nexus, { invocation_id: "key" })
  for (const verb of ["append_note", "prepend_note", "node.append_note"]) {
    const concat = await selectWrite("workflowy_node", input(verb, { node_handle: "x", text: "Body", separator: "EXACT" }))
    assert.equal(concat.apply(["Other"]).params.separator, "EXACT")
  }
})

test("Dock aliases, extraction names, and file arguments are selected cleanly", async () => {
  for (const verb of ["dock.create", "dock.update", "anchor.dock.update"]) {
    const selected = await selectWrite("workflowy_anchor", input(verb, { name: "Title", topic: "Title", note: "Body", description: "Body", dock_handle: "dock" }))
    assert.deepEqual(selected.fields.map((x) => x.path), ["topic", "description"])
    assert.equal(selected.apply(["A", "B"]).params.name, "A")
  }
  const ranges = await selectWrite("workflowy_anchor", input("point.extract", { node_handle: "source", ranges: [{ start_line: 1, end_line: 2, name: "New title" }] }))
  assert.deepEqual(ranges.fields.map((x) => x.path), ["ranges[0].name"])
  assert.equal(ranges.apply(["A"]).params.ranges[0].start_line, 1)

  const files = {
    "E:\\notes\\[ap_ABC123] report.md": "File body",
    "/mnt/e/note.md": "Whole",
    "/mnt/e/part.md": "Part",
    "/mnt/e/nodes.json": JSON.stringify({ nodes: [{ name: "Top", note: "Body" }] }),
  }
  const load = async (path) => { if (!(path in files)) throw new Error("File unavailable"); return files[path] }
  for (const [tool, value, expected] of [
    ["workflowy_anchor", input("point.capture", { parent_handle: "p", note_file: "E:\\notes\\[ap_ABC123] report.md" }), ["content"]],
    ["workflowy_node", input("edit", { node_handle: "x", note_file: "/mnt/e/note.md" }), ["note"]],
    ["workflowy_node", input("append_note", { node_handle: "x", text_file: "/mnt/e/part.md" }), ["text"]],
    ["workflowy_node", input("etch", { parent_handle: "p", nodes_file: "/mnt/e/nodes.json" }), ["nodes[0].name", "nodes[0].note"]],
  ]) {
    const selection = await selectWrite(tool, value, load)
    assert.deepEqual(selection.fields.map((x) => x.path), expected)
    const after = selection.apply(selection.fields.map((x) => x.text + " added"))
    assert.equal(after.params.note_file, undefined)
    assert.equal(after.params.text_file, undefined)
    assert.equal(after.params.nodes_file, undefined)
    if (tool === "workflowy_anchor") assert.equal(after.params.name, "[ap:ABC123] report")
  }
  assert.equal(localPath("E:\\notes\\report.md"), "/mnt/e/notes/report.md")
  assert.throws(() => localPath("\\\\host\\share\\note.md"))
  assert.throws(() => localPath("relative.md"))
})

test("read tools and non-prose writes are not selected", async () => {
  for (const [tool, value] of [
    ["workflowy_node", input("read", { node_handle: "x", query: original })],
    ["workflowy_anchor", input("point.promote", { tags: [original] })],
    ["workflowy_tag", input("add", { tags: [original] })],
    ["shell", { command: original }],
  ]) {
    assert.equal(await selectWrite(tool, value), undefined)
  }
})

test("reads model once from ctx.session.context by event.messageID, or 'not known' with zero model.request cache", async () => {
  const f = await fixture()
  assert.deepEqual(Object.keys(f.sessionHooks), [], "no model.request hook may be registered")
  assert.deepEqual(Object.keys(f.toolHooks), ["execute.before"], "no execute.after hook may be registered")

  const value = input("append_note", { node_handle: "target", text: original })
  const e = makeEvent(value)
  await f.before(e)
  assert.equal(e.input, value)
  assert.equal(f.alerts.length, 1, "alert awaited directly inside execute.before")
  assert.deepEqual(f.contextCalls, [{ sessionID: "ses_hook_test" }])
  assert.deepEqual(f.alerts[0].model, { providerID: "openai", id: "gpt-6.1-sol-fast" })
  assert.equal(f.alerts[0].session, "ses_hook_test")
  assert.equal(f.alerts[0].call, "call_one")

  // Missing messageID match -> "not known"
  const missing = await fixture({ messages: [{ id: "msg_other", model: { providerID: "openai", id: "other" } }] })
  await missing.before(makeEvent(input("append_note", { text: original })))
  assert.equal(missing.alerts[0].model, "not known")

  // Failed ctx.session.context -> visible warning + "not known" (zero silent swallow)
  const failingCtx = {
    session: { context: () => Effect.fail(new Error("session store unavailable")) },
    tool: { hook: (name, cb) => Effect.sync(() => { failingCtx.hook = cb }) },
  }
  const warns = []
  const alerts = []
  await Effect.runPromise(setupSafeguard(failingCtx, {
    cleanup: false,
    bridge: () => Effect.succeed({ results: [{ triggered: true, glue: true, excerpt: original }] }),
    alert: (p) => Effect.sync(() => { alerts.push(p) }),
    warn: (m) => warns.push(m),
  }))
  await Effect.runPromise(failingCtx.hook(makeEvent(input("append_note", { text: original }))))
  assert.equal(alerts[0].model, "not known")
  assert.ok(warns.some((m) => m.includes("session store unavailable")))
})

test("cleanup repairs flagged fields in parallel, validates with --full, and awaits capture after repair returns", async () => {
  const order = []
  let open = 0
  let peak = 0
  const f = await fixture({
    cleanup: true,
    generate: async (prompt, _signal, sessionID) => {
      assert.equal(sessionID, "ses_hook_test")
      order.push("repair:start")
      open++
      peak = Math.max(peak, open)
      await tick()
      open--
      order.push("repair:end")
      return { text: JSON.parse(prompt).field.replace("scheduleddesktop", "scheduled desktop") }
    },
    alert: async (payload) => {
      order.push("alert")
      f.alerts.push(payload)
    },
  })
  const nodes = [
    { name: "Clean title", note: "first scheduleddesktop note" },
    { name: "Another", note: "second scheduleddesktop note" },
  ]
  const raw = input("point.capture", { parent_handle: "p", nodes, _nexus: { invocation_id: "nxi1-same" } })
  const e = makeEvent(raw, "workflowy_anchor")
  await f.before(e)

  assert.equal(f.calls.length, 2, "two detected notes, never the clean titles")
  assert.equal(peak, 2, "repairs run in parallel")
  assert.deepEqual(e.input.params.nodes.map((n) => n.note), ["first scheduled desktop note", "second scheduled desktop note"])
  assert.deepEqual(e.input.params._nexus, { invocation_id: "nxi1-same" })
  assert.equal(nodes[0].note, "first scheduleddesktop note", "raw saved tool input stays untouched")
  assert.equal(order.at(-1), "alert", "capture/alert runs in execute.before AFTER repair returns")
  assert.equal(f.alerts.length, 1)
  assert.equal(f.alerts[0].repair_status, "repaired")
  assert.deepEqual(f.alerts[0].hits.map((h) => h.repair), ["repaired", "repaired"])
  assert.equal(f.alerts[0].short_joins_only, false)
  assert.equal(f.alertContexts.length, 0)
  assert.ok(CLEANUP_INSTRUCTION.includes("Return the COMPLETE repaired field"))
  assert.equal(CLEANUP_MODEL.id, "gpt-6.1-sol")
  assert.equal(CLEANUP_MODEL.effort, "xhigh")
})

test("short_joins_only is true only when every hit has glue === false", async () => {
  assert.equal(shortJoinsOnly([{ glue: false }, { glue: false }]), true)
  assert.equal(shortJoinsOnly([{ glue: false }, { glue: true }]), false)
  assert.equal(shortJoinsOnly([{ glue: undefined }]), false)
  assert.equal(shortJoinsOnly([]), false)

  const shortOnly = await fixture({ glue: false })
  await shortOnly.before(makeEvent(input("append_note", { text: original })))
  assert.equal(shortOnly.alerts[0].short_joins_only, true)
  assert.equal(shortOnly.alerts[0].hits[0].glue, false)
})

test("repair errors, validation rejection, and REPAIR_BOUND_MS leave original unchanged and record repair_status honestly", async () => {
  for (const [label, expectedStatus, generate] of [
    ["provider error", "failed", async () => { throw new Error("Provider refused 429") }],
    ["non-space change", "refused", async () => ({ text: "The scheduled desktop check is still to verify!" })],
    ["fenced output", "refused", async () => ({ text: "```\n" + fixed + "\n```" })],
  ]) {
    const f = await fixture({ cleanup: true, generate })
    const value = input("append_note", { text: original })
    const e = makeEvent(value)
    await f.before(e)
    assert.equal(e.input, value, label)
    assert.equal(f.alerts.length, 1, label)
    assert.equal(f.alerts[0].repair_status, expectedStatus, label)
    assert.match(f.alerts[0].hits[0].repair, /^failed \(/, label)
    assert.ok(f.warnings.length >= 1, `${label} must log visibly`)
  }

  // REPAIR_BOUND_MS expires -> repair failed only; original write proceeds; alert captures failure
  let release
  const bounded = await fixture({
    cleanup: true,
    repairBoundMs: 25,
    generate: () => new Promise((resolve) => { release = resolve }),
  })
  const value = input("append_note", { text: original })
  const e = makeEvent(value)
  await bounded.before(e)
  assert.equal(e.input, value)
  assert.equal(bounded.calls[0].signal.aborted, true, "repair bound aborts in-flight HTTP request")
  assert.equal(bounded.alerts[0].repair_status, "failed")
  assert.match(bounded.alerts[0].hits[0].repair, /^failed \(/)
  assert.ok(bounded.warnings.length >= 1)
  release({ text: fixed })
  await tick()
  assert.equal(e.input, value)
})

test("aggregateRepairStatus and mixed multi-field outcomes never claim repaired on partial failure or refusal", async () => {
  assert.equal(aggregateRepairStatus(false, ["none"]), "none")
  assert.equal(aggregateRepairStatus(true, ["unchanged"]), "none")
  assert.equal(aggregateRepairStatus(true, ["repaired", "unchanged"]), "repaired")
  assert.equal(aggregateRepairStatus(true, ["repaired", "refused"]), "refused")
  assert.equal(aggregateRepairStatus(true, ["repaired", "failed"]), "failed")
  assert.equal(aggregateRepairStatus(true, ["refused", "failed"]), "failed")
  assert.deepEqual(alertArgs("call_99", "/fake/oc.sh"), ["/fake/oc.sh", "runon_alert", "--parent", "[ap:ELHX6D]", "--key", "call_99"])
  assert.deepEqual(alertArgs(undefined, "/fake/oc.sh"), ["/fake/oc.sh", "runon_alert", "--parent", "[ap:ELHX6D]"])

  // Mixed fields: first succeeds, second fails -> top-level repair_status="failed", per-field outcomes kept.
  let idx = 0
  const mixedFail = await fixture({
    cleanup: true,
    generate: async (prompt) => {
      idx++
      if (idx === 1) return { text: JSON.parse(prompt).field.replace("scheduleddesktop", "scheduled desktop") }
      throw new Error("second field HTTP 500")
    },
  })
  const evMixed = makeEvent(
    input("point.capture", {
      parent_handle: "p",
      nodes: [
        { name: "Clean", note: "first scheduleddesktop note" },
        { name: "Clean", note: "second scheduleddesktop note" },
      ],
    }),
    "workflowy_anchor",
  )
  await mixedFail.before(evMixed)
  assert.equal(mixedFail.alerts[0].repair_status, "failed")
  assert.equal(mixedFail.alerts[0].hits[0].repair, "repaired")
  assert.match(mixedFail.alerts[0].hits[1].repair, /^failed \(second field HTTP 500\)/)

  // Mixed fields: first succeeds, second rejected by validator -> top-level repair_status="refused".
  let idxRef = 0
  const mixedRefuse = await fixture({
    cleanup: true,
    generate: async (prompt) => {
      idxRef++
      if (idxRef === 1) return { text: JSON.parse(prompt).field.replace("scheduleddesktop", "scheduled desktop") }
      return { text: JSON.parse(prompt).field + "!" }
    },
  })
  await mixedRefuse.before(
    makeEvent(
      input("point.capture", {
        parent_handle: "p",
        nodes: [
          { name: "Clean", note: "first scheduleddesktop note" },
          { name: "Clean", note: "second scheduleddesktop note" },
        ],
      }),
      "workflowy_anchor",
    ),
  )
  assert.equal(mixedRefuse.alerts[0].repair_status, "refused")
  assert.equal(mixedRefuse.alerts[0].hits[0].repair, "repaired")
  assert.match(mixedRefuse.alerts[0].hits[1].repair, /^failed \(validation rejected/)

  // Valid unchanged repair -> top-level repair_status="none".
  const unchanged = await fixture({
    cleanup: true,
    generate: async (prompt) => ({ text: JSON.parse(prompt).field }),
  })
  await unchanged.before(makeEvent(input("append_note", { text: original })))
  assert.equal(unchanged.alerts[0].repair_status, "none")
  assert.equal(unchanged.alerts[0].hits[0].repair, "unchanged")

  // Disabled cleanup -> top-level repair_status="none" and alertContext carries native call_id + sessionID.
  const disabled = await fixture({ cleanup: false })
  await disabled.before(makeEvent(input("append_note", { text: original })))
  assert.equal(disabled.alerts[0].repair_status, "none")
  assert.equal(disabled.alertContexts[0].key, "call_one")
  assert.equal(disabled.alertContexts[0].sessionID, "ses_hook_test")
})

test("fiber interruption aborts in-flight repair immediately and propagates without capture or mutation", async () => {
  let seenSignal
  const f = await fixture({
    cleanup: true,
    repairBoundMs: 60_000,
    generate: (_prompt, signal) => {
      seenSignal = signal
      return new Promise(() => {})
    },
  })
  const controller = new AbortController()
  const value = input("append_note", { text: original })
  const e = makeEvent(value)
  const running = f.before(e, { signal: controller.signal })
  await tick()
  assert.ok(seenSignal && !seenSignal.aborted)
  controller.abort()
  await assert.rejects(() => running, /interrupted/)
  assert.equal(seenSignal.aborted, true, "fiber interrupt aborts repair AbortSignal immediately")
  assert.equal(e.input, value)
  assert.equal(f.alerts.length, 0, "interrupted fiber must not capture after abort")
})

test("no capture-once claim (Window A): re-running same call identity runs detect, repair, and capture again", async () => {
  const f = await fixture({ cleanup: true })
  const raw = input("append_note", { text: original, _nexus: { invocation_id: "nxi1-same-key", intent: "invoke" } })
  const first = makeEvent(raw)
  const second = makeEvent(raw)
  await f.before(first)
  await f.before(second)
  assert.equal(first.input.params.text, fixed)
  assert.equal(second.input.params.text, fixed)
  assert.equal(f.calls.length, 2, "no global DECISIONS cache suppresses a second run")
  assert.equal(f.alerts.length, 2, "Window A: each hook run captures honestly with no capture-once claim")
})

test("alert failures (incl. O21 not_attested) and detector failures log visibly and let original write proceed", async () => {
  const unattested = await fixture({
    alert: async () => { throw new Error("not_attested: O21 sender pending") },
  })
  const e1 = makeEvent(input("append_note", { text: original }))
  await unattested.before(e1)
  assert.ok(unattested.warnings.some((w) => w.includes("not_attested")))

  const broken = await fixture({
    bridge: async () => { throw new Error("Python detector crashed") },
  })
  const v2 = input("append_note", { text: original })
  const e2 = makeEvent(v2)
  await broken.before(e2)
  assert.equal(e2.input, v2)
  assert.ok(broken.warnings.some((w) => w.includes("Python detector crashed")))

  const off = await fixture({
    tap: false,
    cleanup: false,
    bridge: async () => { throw new Error("Must not run") },
  })
  await off.before(makeEvent(input("append_note", { text: original })))
  assert.equal(off.calls.length + off.alerts.length + off.warnings.length, 0)
})

test("cleanupText routes through oc-payload-proxy OpenAI route carrying the hooked sessionID (no direct OpenAI URL or random id)", async () => {
  const ctx = {
    integration: {
      connection: {
        active: (provider) => Effect.sync(() => { assert.equal(provider, "openai"); return { id: "active" } }),
        resolve: (connection) => Effect.sync(() => { assert.equal(connection.id, "active"); return { type: "oauth", access: "inert-test-token" } }),
      },
    },
  }
  const controller = new AbortController()
  let calls = 0
  const sse = (events) => new Response(events.map((ev) => `event: ${ev.type}\ndata: ${JSON.stringify(ev)}\n\n`).join("") + "data: [DONE]\n\n")
  const send = async (url, request) => {
    calls++
    assert.equal(url, "http://127.0.0.1:4097/openai/v1/responses", "must route through oc-payload-proxy")
    assert.equal(request.signal, controller.signal)
    assert.equal(request.headers.Authorization, "Bearer inert-test-token")
    assert.equal(request.headers["session-id"], "ses_real_hooked_123")
    assert.equal(request.headers["x-opencode-session-id"], "ses_real_hooked_123")
    const body = JSON.parse(request.body)
    assert.equal(body.model, "gpt-6.1-sol")
    assert.equal(body.reasoning.effort, "xhigh")
    assert.equal(body.instructions, CLEANUP_INSTRUCTION)
    assert.equal(body.store, false)
    assert.deepEqual(body.tools, [])
    assert.equal(body.input[0].content[0].text, "Whole prompt")
    return sse([
      { type: "response.output_text.delta", delta: "Repaired" },
      {
        type: "response.completed",
        response: {
          status: "completed",
          usage: { total_tokens: 4 },
          output: [{ type: "reasoning" }, { type: "message", content: [{ type: "output_text", text: "Repaired field" }] }],
        },
      },
    ])
  }
  const result = await cleanupText(ctx, "Whole prompt", "ses_real_hooked_123", controller.signal, send)
  assert.equal(result.text, "Repaired field")
  assert.equal(calls, 1)

  await assert.rejects(() => cleanupText(ctx, "Whole prompt", "", controller.signal, send), /Missing hooked sessionID/)
  await assert.rejects(
    () => cleanupText(ctx, "Whole prompt", "ses_real_hooked_123", controller.signal, async () => { calls++; return new Response("", { status: 429 }) }),
    /HTTP 429/,
  )
  assert.equal(calls, 2, "one failed HTTP call is never retried")
  await assert.rejects(
    () => cleanupText(ctx, "Whole prompt", "ses_real_hooked_123", controller.signal, async () => sse([{ type: "response.incomplete", response: { status: "incomplete", output: [] } }])),
    /incomplete/,
  )
  const keyOnly = {
    integration: {
      connection: {
        active: () => Effect.succeed({ id: "a" }),
        resolve: () => Effect.succeed({ type: "key", key: "k" }),
      },
    },
  }
  await assert.rejects(() => cleanupText(keyOnly, "Whole prompt", "ses_real_hooked_123", controller.signal, send), /ChatGPT-plan login/)
  assert.equal(calls, 2)
})

test("actual Python detector bridge and --full validator with Unicode offsets and fenced YAML", () => {
  const root = mkdtempSync(join(tmpdir(), "runon-py-test-"))
  try {
    const vocabulary = join(root, "words.json")
    writeFileSync(
      vocabulary,
      JSON.stringify(Object.fromEntries("scheduled desktop old byte assertion failure".split(" ").map((word) => [word, 20]))),
    )
    const detector = fileURLToPath(new URL("./runon_detector.py", import.meta.url))
    const run = (payload) =>
      JSON.parse(execFileSync("python3", [detector, "--bridge", "--vocabulary", vocabulary], { input: JSON.stringify(payload), encoding: "utf8", timeout: 5000 }))
    const before = '😀\n```yaml\nrecord: "' + "scheduleddesktop oldbyteassertionfailure ".repeat(20) + '"\n```'
    const detected = run({ texts: [before] }).results[0]
    assert.equal(detected.triggered, true)
    assert.equal(detected.glue, true)

    const gate = run({
      full: [
        [before, before.replaceAll("scheduleddesktop", "scheduled desktop")],
        ["see [ap:ABC123] now", "see [ap:ABC 123] now"],
        ["Plain text", "Plain text!"],
        ["Plain text\n", "Plain text"],
      ],
    }).results
    assert.equal(gate[0].valid, true)
    assert.equal(gate[0].text, before.replaceAll("scheduleddesktop", "scheduled desktop"))
    assert.equal(gate[1].valid, true)
    assert.equal(gate[1].text, "see [ap:ABC123] now", "a space inside a handle is dropped")
    assert.equal(gate[1].dropped, 1)
    assert.deepEqual([gate[2].valid, gate[2].text], [false, "Plain text"])
    assert.deepEqual([gate[3].valid, gate[3].text], [false, "Plain text\n"])
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test("joined real producer/consumer: plugins/runon-safeguard.ts -> runScopedJSON (O21 clean env) -> real scripts/oc_runon_alert.py + SQLite", async () => {
  const root = mkdtempSync(join(tmpdir(), "runon-joined-e2e-"))
  try {
    const dbPath = join(root, "engine.sqlite3")
    const receiptsDir = join(root, "receipts")
    const capturesLog = join(root, "captures.jsonl")
    const envLog = join(root, "env-seen.jsonl")
    const closeMidFlag = join(root, "close-mid.flag")
    const ocWrapper = join(root, "oc-alert-wrapper.sh")

    // Seed private tmp SQLite store with open and closed OpenCode sessions.
    execFileSync(
      "python3",
      [
        "-c",
        `
import sys
sys.path.insert(0, ${JSON.stringify(SCRIPTS_DIR)})
from engine.state import schema as state_schema
from engine.store import Store
store = Store.open(${JSON.stringify(dbPath)}, create=True)
try:
    state_schema.ensure(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, started_at, close_requested_at, program_kind, close_on_done) "
            "VALUES ('ses_joined_open', 'opencode', 'worker', 0, 0, 1000.0, NULL, 'freestanding', 0)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, started_at, close_requested_at, program_kind, close_on_done) "
            "VALUES ('ses_joined_closed', 'opencode', 'worker', 0, 0, 1000.0, 1500.0, 'freestanding', 0)"
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, started_at, close_requested_at, program_kind, close_on_done) "
            "VALUES ('ses_joined_mid', 'opencode', 'worker', 0, 0, 1000.0, NULL, 'freestanding', 0)"
        )
finally:
    store.close()
`,
      ],
      { encoding: "utf8" },
    )

    // Wrapper runs REAL oc_runon_alert.main with injected tmp Store, fake capture, and tmp receipts,
    // preserving stdin pipe straight from plugins/index.ts::runScopedJSON.
    const alertRunnerPy = join(root, "run_alert_joined.py")
    writeFileSync(
      alertRunnerPy,
      `import json, os, sys
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(SCRIPTS_DIR)})
import oc_runon_alert as mod
from engine.store import Store

env_record = {
    k: os.environ.get(k)
    for k in (
        "OPENCODE_SESSION_ID",
        "CC_CONTEXT_EXECUTION_ID",
        "CC_CONTEXT_GENERATION",
        "CC_CONTEXT_BINDING",
        "AGY_CONTEXT_EXECUTION_ID",
        "AGY_CONTEXT_GENERATION",
        "AGY_CONTEXT_BINDING",
    )
}
with open(${JSON.stringify(envLog)}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "env": env_record}) + "\\n")

store = Store.open(${JSON.stringify(dbPath)})
try:
    async def fake_capture(parent, text, label):
        with open(${JSON.stringify(capturesLog)}, "a", encoding="utf-8") as cf:
            cf.write(json.dumps({"parent": parent, "label": label, "text": text}) + "\\n")
        if Path(${JSON.stringify(closeMidFlag)}).exists():
            with store.write("state") as tx:
                tx.execute(
                    "UPDATE sessions SET close_requested_at = 2500.0 WHERE id = ?",
                    ("ses_joined_mid",),
                )
        return "[ap:CAPJOIN1]"

    rc = mod.main(
        sys.argv[1:],
        stdin=sys.stdin,
        store=store,
        env=dict(os.environ),
        root=Path(${JSON.stringify(receiptsDir)}),
        capture_fn=fake_capture,
    )
finally:
    store.close()
raise SystemExit(rc)
`,
      { encoding: "utf8" },
    )
    writeFileSync(
      ocWrapper,
      `#!/usr/bin/env bash
set -euo pipefail
if [ "\${1:-}" = "runon_alert" ]; then shift; fi
exec python3 ${JSON.stringify(alertRunnerPy)} "$@"
`,
      { encoding: "utf8", mode: 0o755 },
    )

    const queryMessages = () =>
      JSON.parse(
        execFileSync(
          "python3",
          [
            "-c",
            `
import json, sys
sys.path.insert(0, ${JSON.stringify(SCRIPTS_DIR)})
from engine.store import Store
store = Store.reader(${JSON.stringify(dbPath)})
try:
    rows = [dict(r) for r in store.read("SELECT id, kind, sender, \\"to\\", key, body, record FROM messages ORDER BY id ASC")]
    print(json.dumps(rows))
finally:
    store.close()
`,
          ],
          { encoding: "utf8" },
        ),
      )

    const readJsonl = (path) =>
      (() => {
        try {
          return readFileSync(path, "utf8").trim().split("\n").filter(Boolean).map((line) => JSON.parse(line))
        } catch {
          return []
        }
      })()

    const poisonedBaseEnv = {
      ...process.env,
      CC_CONTEXT_EXECUTION_ID: "cc-poison-stale",
      CC_CONTEXT_GENERATION: "9",
      CC_CONTEXT_BINDING: "secret-poison",
      AGY_CONTEXT_EXECUTION_ID: "agy-poison-stale",
      AGY_CONTEXT_GENERATION: "4",
      AGY_CONTEXT_BINDING: "agy-poison",
      OPENCODE_SESSION_ID: "ses_poison_stale",
    }

    let beforeHook
    const warnings = []
    let mode = "repair"
    const ctx = {
      session: {
        context: () => Effect.succeed([{ id: "msg_j", model: { providerID: "openai", id: "gpt-6.1-sol" } }]),
      },
      tool: { hook: (_n, cb) => Effect.sync(() => { beforeHook = cb }) },
    }
    await Effect.runPromise(
      setupSafeguard(ctx, {
        cleanup: true,
        ocSh: ocWrapper,
        baseEnv: poisonedBaseEnv,
        warn: (m) => warnings.push(m),
        bridge: (req) =>
          Effect.sync(() =>
            "full" in req
              ? {
                  results: req.full.map(([before, after]) =>
                    spacesOnly(before, after) ? { valid: true, text: after } : { valid: false, text: before },
                  ),
                }
              : {
                  results: req.texts.map((text) => ({
                    triggered: text.includes("scheduleddesktop") || text.includes("at20"),
                    glue: text.includes("scheduleddesktop"),
                    excerpt: text,
                  })),
                },
          ),
        generate: async (prompt) => {
          if (mode === "fail") throw new Error("upstream 503")
          if (mode === "refuse") return { text: JSON.parse(prompt).field + "!" }
          return { text: JSON.parse(prompt).field.replace("scheduleddesktop", "scheduled desktop") }
        },
      }),
    )

    // 1. Successful repair: clean O21 env strips CC/AGY/stale vars, passes --key call_ok_1, commits Mail notice.
    const ev1 = {
      tool: "workflowy_node",
      input: input("append_note", { text: original }),
      sessionID: "ses_joined_open",
      messageID: "msg_j",
      id: "call_ok_1",
      agent: "quick-sol61-xhigh",
    }
    await Effect.runPromise(beforeHook(ev1))
    assert.equal(ev1.input.params.text, "The scheduled desktop check is stilltoverify.")
    assert.equal(warnings.length, 0, `unexpected warnings: ${warnings.join("; ")}`)

    const seen1 = readJsonl(envLog)
    assert.equal(seen1.length, 1)
    assert.deepEqual(seen1[0].argv, ["--parent", "[ap:ELHX6D]", "--key", "call_ok_1"])
    assert.equal(seen1[0].env.OPENCODE_SESSION_ID, "ses_joined_open")
    assert.equal(seen1[0].env.CC_CONTEXT_EXECUTION_ID, null)
    assert.equal(seen1[0].env.CC_CONTEXT_GENERATION, null)
    assert.equal(seen1[0].env.CC_CONTEXT_BINDING, null)
    assert.equal(seen1[0].env.AGY_CONTEXT_EXECUTION_ID, null)
    assert.equal(seen1[0].env.AGY_CONTEXT_GENERATION, null)
    assert.equal(seen1[0].env.AGY_CONTEXT_BINDING, null)

    let msgs = queryMessages()
    assert.equal(msgs.length, 1)
    assert.equal(msgs[0].key, "runon:ses_joined_open:call_ok_1")
    assert.equal(msgs[0].sender, "ses_joined_open")
    assert.equal(msgs[0].to, "role:primary")
    assert.match(msgs[0].body, /Repair status: repaired/)
    assert.equal(readJsonl(capturesLog).length, 1)

    // 2. Same-key dedup (Window B): same session + call_ok_1 skips second capture and commits zero second notice.
    await Effect.runPromise(
      beforeHook({
        tool: "workflowy_node",
        input: input("append_note", { text: original }),
        sessionID: "ses_joined_open",
        messageID: "msg_j",
        id: "call_ok_1",
        agent: "quick-sol61-xhigh",
      }),
    )
    assert.equal(readJsonl(capturesLog).length, 1, "Window B key pre-check skips duplicate capture")
    assert.equal(queryMessages().length, 1, "same-key dedup keeps one notice row")

    // 3. Repair failure preserved verbatim as repair_status="failed" (never "repaired").
    mode = "fail"
    const rawFail = input("append_note", { text: original })
    const evFail = {
      tool: "workflowy_node",
      input: rawFail,
      sessionID: "ses_joined_open",
      messageID: "msg_j",
      id: "call_fail_1",
      agent: "quick-sol61-xhigh",
    }
    await Effect.runPromise(beforeHook(evFail))
    assert.equal(evFail.input, rawFail, "failed repair lets original write proceed unchanged")
    msgs = queryMessages()
    assert.equal(msgs.length, 2)
    assert.equal(msgs[1].key, "runon:ses_joined_open:call_fail_1")
    assert.match(msgs[1].body, /Repair status: failed/)
    assert.doesNotMatch(msgs[1].body, /Repair status: repaired/)

    // 4. Validator rejection preserved verbatim as repair_status="refused".
    mode = "refuse"
    await Effect.runPromise(
      beforeHook({
        tool: "workflowy_node",
        input: input("append_note", { text: original }),
        sessionID: "ses_joined_open",
        messageID: "msg_j",
        id: "call_refuse_1",
        agent: "quick-sol61-xhigh",
      }),
    )
    msgs = queryMessages()
    assert.equal(msgs.length, 3)
    assert.equal(msgs[2].key, "runon:ses_joined_open:call_refuse_1")
    assert.match(msgs[2].body, /Repair status: refused/)

    // 5. Short-join silence (non-TEST captures silently, zero Mail row); labelled TEST short join notifies!
    mode = "repair"
    const capCountBeforeShort = readJsonl(capturesLog).length
    await Effect.runPromise(
      beforeHook({
        tool: "workflowy_node",
        input: input("append_note", { text: "count at20 rows" }),
        sessionID: "ses_joined_open",
        messageID: "msg_j",
        id: "call_short_silent",
        agent: "quick-sol61-xhigh",
      }),
    )
    assert.equal(readJsonl(capturesLog).length, capCountBeforeShort + 1, "short join still captures")
    assert.equal(queryMessages().length, 3, "non-TEST short join sends zero Mail notice")

    await Effect.runPromise(
      beforeHook({
        tool: "workflowy_node",
        input: input("append_note", { text: "TEST count at20 rows" }),
        sessionID: "ses_joined_open",
        messageID: "msg_j",
        id: "call_short_test",
        agent: "quick-sol61-xhigh",
      }),
    )
    msgs = queryMessages()
    assert.equal(msgs.length, 4, "TEST short join sends Mail notice")
    assert.equal(msgs[3].key, "runon:ses_joined_open:call_short_test")

    // 6. Subject already closed before capture -> zero capture, zero Mail (both short-join and glued).
    const capBeforeClosed = readJsonl(capturesLog).length
    await Effect.runPromise(
      beforeHook({
        tool: "workflowy_node",
        input: input("append_note", { text: "count at20 rows" }),
        sessionID: "ses_joined_closed",
        messageID: "msg_j",
        id: "call_closed_short",
        agent: "quick-sol61-xhigh",
      }),
    )
    await Effect.runPromise(
      beforeHook({
        tool: "workflowy_node",
        input: input("append_note", { text: original }),
        sessionID: "ses_joined_closed",
        messageID: "msg_j",
        id: "call_closed_glue",
        agent: "quick-sol61-xhigh",
      }),
    )
    assert.equal(readJsonl(capturesLog).length, capBeforeClosed, "closed subject must never capture")
    assert.equal(queryMessages().length, 4, "closed subject must never send Mail")

    // 7. Subject closes BETWEEN capture and Mail -> capture lands, Mail skipped cleanly!
    writeFileSync(closeMidFlag, "1\n", "utf8")
    const capBeforeMid = readJsonl(capturesLog).length
    const warningsBeforeMid = warnings.length
    await Effect.runPromise(
      beforeHook({
        tool: "workflowy_node",
        input: input("append_note", { text: original }),
        sessionID: "ses_joined_mid",
        messageID: "msg_j",
        id: "call_close_mid",
        agent: "quick-sol61-xhigh",
      }),
    )
    assert.equal(readJsonl(capturesLog).length, capBeforeMid + 1, "capture ran before subject closed")
    assert.equal(queryMessages().length, 4, "pre-Mail subject close fence must skip Mail.send")
    assert.equal(warnings.length, warningsBeforeMid, "clean fence skip exits 0 without false alert failure warning")
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
