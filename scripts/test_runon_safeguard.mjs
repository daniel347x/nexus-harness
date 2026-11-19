// Targeted hook tests. No live provider, host, daemon or Workflowy writes.
// node --test scripts/test_runon_safeguard.mjs
import assert from "node:assert/strict"
import test from "node:test"
import { execFileSync } from "node:child_process"
import { mkdtempSync, writeFileSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import Plugin, { TAP_ENABLED, CLEANUP_ENABLED, CLEANUP_MODEL, CLEANUP_INSTRUCTION, selectWrite, localPath, cleanupPrompt, cleanupText, setupSafeguard } from "../plugins/runon-safeguard.ts"
import InvocationPlugin from "../plugins/mcp-fetch-timeout.ts"

const input = (verb, params) => ({ verb, params })
const event = (value, tool = "workflowy_node") => ({ tool, input: value, sessionID: "ses_test", messageID: "msg_one", id: "call_one", agent: "quick-sol61-fast-max" })
const tick = () => new Promise((resolve) => setImmediate(resolve))
const original = "The scheduleddesktop check is stilltoverify."
const fixed = "The scheduled desktop check is still to verify."
// The whole-field gate, simulated: ASCII spaces added and nothing else, else the original.
const spacesOnly = (before, after) => typeof after === "string" && after.replaceAll(" ", "") === before.replaceAll(" ", "")

async function fixture(options = {}) {
  const toolHooks = {}, sessionHooks = {}, alerts = [], calls = [], warnings = [], gated = []
  const ctx = {
    session: { hook: async (name, callback) => { sessionHooks[name] = callback },
      context: async () => ({ data: [{ id: "msg_one", model: { providerID: "openai", id: "gpt-6.1-sol-fast" } }] }) },
    tool: { hook: async (name, callback) => { toolHooks[name] = callback } },
  }
  const generate = async (prompt, signal) => { calls.push({ prompt, signal }); return options.generate ? options.generate(prompt, signal) : { text: fixed } }
  await setupSafeguard(ctx, {
    cleanup: false, // Tap-only fixtures stay explicit; cleanup cases opt in below.
    bridge: async (request) => "full" in request
      ? (gated.push(request.full), { results: request.full.map(([before, after]) =>
          spacesOnly(before, after) ? { valid: true, text: after } : { valid: false, text: before }) })
      : { results: request.texts.map((text) => ({ triggered: text.includes("scheduleddesktop"), excerpt: text })) },
    alert: async (payload) => { alerts.push(payload) }, warn: (message) => warnings.push(message), decisions: new Map(), ...options, generate,
  })
  return { before: toolHooks["execute.before"], after: toolHooks["execute.after"], model: sessionHooks["model.request"], alerts, calls, warnings, gated, ctx }
}

test("one optional default export; permanent tap and live-qualified cleanup on", () => {
  assert.equal(TAP_ENABLED, true)
  assert.equal(CLEANUP_ENABLED, true)
  assert.equal(Plugin.id, "opencode-companion.runon-safeguard")
  assert.equal(Plugin.setup, setupSafeguard)
})

test("selector covers capture, recursive stringified ETCH, stringified params and qualified aliases", async () => {
  const capture = input("anchor.point.capture", JSON.stringify({ parent_uuid: "parent", content: "Body", name: "Title", tags: ["exact-tag"] }))
  const selected = await selectWrite("workflowy_anchor", capture)
  assert.deepEqual(selected.fields.map((x) => x.path), ["name", "content"])
  assert.deepEqual(JSON.parse(selected.apply(["New title", "New body"]).params), { parent_uuid: "parent", name: "New title", content: "New body", tags: ["exact-tag"] })
  assert.equal(JSON.parse(capture.params).name, "Title", "never mutate saved raw input")
  const value = input("etch", { parent_id: "parent", nodes: JSON.stringify([{ name: "Top", note: "Body", children: [{ name: "Child", note: "Child body" }] }]) + "}" })
  const forest = await selectWrite("workflowy_node", value)
  assert.deepEqual(forest.fields.map((x) => x.path), ["nodes[0].name", "nodes[0].note", "nodes[0].children[0].name", "nodes[0].children[0].note"])
  assert.equal(forest.apply(["A", "B", "C", "D"]).params.nodes[0].children[0].note, "D")
})

test("edit selector changes only replacement aliases, never searches or separators or invocation identity", async () => {
  const value = input("edit.node", { node_id: "target", name: "Title", note: "Whole", note_search: "EXACT", note_replace: "Replacement",
    note_edits: JSON.stringify([{ oldText: "OLD", newText: "New", replace: "New", replace_all: false }, { search: "Remove" }]), _nexus: { invocation_id: "key" } })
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

test("Dock aliases and extraction names are newly written text", async () => {
  for (const verb of ["dock.create", "dock.update", "anchor.dock.update"]) {
    const selected = await selectWrite("workflowy_anchor", input(verb, { name: "Title", topic: "Title", note: "Body", description: "Body", dock_handle: "dock" }))
    assert.deepEqual(selected.fields.map((x) => x.path), ["topic", "description"])
    assert.equal(selected.apply(["A", "B"]).params.name, "A")
  }
  const ranges = await selectWrite("workflowy_anchor", input("point.extract", { node_handle: "source", ranges: [{ start_line: 1, end_line: 2, name: "New title" }] }))
  assert.deepEqual(ranges.fields.map((x) => x.path), ["ranges[0].name"])
  assert.equal(ranges.apply(["A"]).params.ranges[0].start_line, 1)
})

test("file arguments are scanned by contents and only become inline text after an accepted repair", async () => {
  const files = { "E:\\notes\\[ap_ABC123] report.md": "File body", "/mnt/e/note.md": "Whole", "/mnt/e/part.md": "Part",
    "/mnt/e/nodes.json": JSON.stringify({ nodes: [{ name: "Top", note: "Body" }] }) }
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
    assert.ok(Object.keys(value.params).some((x) => x.endsWith("file")), "the caller's original file arguments stay exact")
  }
  assert.equal(localPath("E:\\notes\\report.md"), "/mnt/e/notes/report.md")
  assert.throws(() => localPath("\\\\host\\share\\note.md"))
  assert.throws(() => localPath("relative.md"))
})

test("read tools and non-prose writes are not selected", async () => {
  for (const [tool, value] of [
    ["workflowy_node", input("read", { node_handle: "x", query: original })],
    ["workflowy_anchor", input("point.promote", { tags: [original] })],
    ["workflowy_tag", input("add", { tags: [original] })], ["shell", { command: original }],
  ]) assert.equal(await selectWrite(tool, value), undefined)
})

test("tap notifies every OpenCode model, correlates primary models only, and never mutates input", async () => {
  const f = await fixture()
  f.model({ kind: "primary", sessionID: "ses_test", model: { providerID: "openrouter", id: "another-model" } })
  f.model({ kind: "title", sessionID: "ses_test", model: { providerID: "anthropic", id: "title-model" } })
  const value = input("append_note", { node_handle: "target", text: original })
  const e = event(value)
  await f.before(e); await tick()
  assert.equal(e.input, value)
  assert.equal(f.calls.length, 0)
  assert.equal(f.alerts.length, 1)
  assert.equal(f.alerts[0].model.id, "another-model")
  assert.equal(f.alerts[0].target, "target")
  assert.equal(f.alerts[0].call, "call_one")
  assert.equal(f.alerts[0].hits[0].excerpt, original)
  const clean = event(input("append_note", { text: fixed }))
  await f.before(clean); await tick()
  assert.equal(f.alerts.length, 1)
  assert.equal(f.warnings.length, 0)
})

test("hot-load exact-message model fallback and labelled test routing", async () => {
  const f = await fixture()
  const e = event(input("append_note", { text: "TEST live proof\n" + original }))
  await f.before(e); await tick()
  assert.equal(f.alerts[0].label, "TEST")
  assert.equal(f.alerts[0].model.id, "gpt-6.1-sol-fast")
})

test("cleanup is one stateless whole-field call per detected field, gated before execution substitution", async () => {
  const f = await fixture({ cleanup: true })
  const value = input("append_note", { text: original, node_handle: "target", separator: "EXACT", _nexus: { invocation_id: "key" } })
  const e = event(value)
  await f.before(e); await tick()
  assert.equal(e.input.params.text, fixed)
  assert.equal(value.params.text, original, "the raw saved tool input is not repaired")
  assert.equal(e.input.params.separator, "EXACT")
  assert.deepEqual(e.input.params._nexus, { invocation_id: "key" })
  assert.equal(f.calls.length, 1)
  const prompt = JSON.parse(f.calls[0].prompt)
  assert.equal(prompt.field, original)
  assert.equal(prompt.field_type, "text")
  assert.deepEqual(f.gated, [[[original, fixed]]], "the answer goes through the whole-field gate")
  assert.ok(CLEANUP_INSTRUCTION.includes("Return the COMPLETE repaired field"))
  assert.equal(CLEANUP_MODEL.id, "gpt-6.2-sol")
  assert.equal(CLEANUP_MODEL.effort, "xhigh")
  assert.equal(f.alerts.length, 1)
})

test("only detected fields are sent, each on its own and all at once", async () => {
  let open = 0, peak = 0
  const f = await fixture({ cleanup: true, generate: async (prompt) => {
    open++; peak = Math.max(peak, open); await tick(); open--
    return { text: JSON.parse(prompt).field.replace("scheduleddesktop", "scheduled desktop") }
  } })
  const nodes = [{ name: "Clean title", note: "first scheduleddesktop note" }, { name: "Another", note: "second scheduleddesktop note" }]
  const e = event(input("point.capture", { parent_handle: "p", nodes }), "workflowy_anchor")
  await f.before(e)
  assert.equal(f.calls.length, 2, "two detected notes, never the clean titles")
  assert.equal(peak, 2, "the repairs run in parallel")
  assert.deepEqual(e.input.params.nodes.map((node) => node.note), ["first scheduled desktop note", "second scheduled desktop note"])
  assert.deepEqual(e.input.params.nodes.map((node) => node.name), ["Clean title", "Another"])
})

test("an unchanged answer is a no-op and leaves original arguments byte exact", async () => {
  const f = await fixture({ cleanup: true, generate: async () => ({ text: original }) })
  const value = input("append_note", { text: original })
  const e = event(value)
  await f.before(e)
  assert.equal(e.input, value)
  assert.equal(f.calls.length, 1)
})

test("provider errors, changed content and a deadline all fail open once", async () => {
  for (const generate of [async () => { throw new Error("Provider refused") },
    async () => ({ text: "The scheduled desktop check is still to verify!" }), async () => ({ text: "```\n" + fixed + "\n```" })]) {
    const f = await fixture({ cleanup: true, generate })
    const value = input("append_note", { text: original }), e = event(value)
    await f.before(e)
    assert.equal(e.input, value)
    assert.equal(f.calls.length, 1)
  }
  let finish
  const f = await fixture({ cleanup: true, cleanupDeadlineMs: 15, generate: () => new Promise((resolve) => { finish = resolve }) })
  const value = input("append_note", { text: original }), e = event(value)
  await f.before(e)
  assert.equal(e.input, value)
  assert.equal(f.calls[0].signal.aborted, true, "the deadline cancels the provider fetch")
  finish({ text: fixed }); await tick()
  assert.equal(e.input, value, "a late answer never mutates an already released call")
  assert.equal(f.calls.length, 1)
})

test("notice failures or hung notices cannot delay or reject a write; detection errors also pass through", async () => {
  const f = await fixture({ alert: () => new Promise(() => {}) })
  const e = event(input("append_note", { text: original }))
  await f.before(e)
  assert.equal(f.calls.length, 0)
  const broken = await fixture({ bridge: async () => { throw new Error("Python unavailable") } })
  const value = input("append_note", { text: original }), failed = event(value)
  await broken.before(failed)
  assert.equal(failed.input, value)
  assert.equal(broken.warnings.length, 1)
})

test("both switches off are a no-op even with unavailable dependencies", async () => {
  const f = await fixture({ tap: false, cleanup: false, bridge: async () => { throw new Error("Must not run") } })
  await f.before(event(input("append_note", { text: original })))
  assert.equal(f.calls.length + f.alerts.length + f.warnings.length, 0)
})

test("existing invocation recovery keeps the same cleaned payload and current carrier with no second call", async () => {
  const decisions = new Map()
  const f = await fixture({ cleanup: true, decisions })
  const value = input("append_note", { text: original, _nexus: { invocation_id: "key-one", intent: "invoke" } })
  const first = event(value)
  await f.before(first)
  f.after({ ...first, status: "error" })
  const recovery = event(input("append_note", { text: original, _nexus: { invocation_id: "key-one", intent: "recover" } }))
  await f.before(recovery)
  assert.equal(recovery.input.params.text, fixed)
  assert.equal(recovery.input.params._nexus.intent, "recover")
  assert.equal(f.calls.length, 1)
  assert.equal(f.alerts.length, 1)
  const switchedOff = await fixture({ cleanup: false, decisions })
  const offRecovery = event(input("append_note", { text: original, _nexus: { invocation_id: "key-one", intent: "recover" } }))
  await switchedOff.before(offRecovery)
  assert.equal(offRecovery.input.params.text, fixed, "switching off starts no cleanup but preserves an already chosen recovery payload")
  f.after({ ...recovery, status: "completed" })
  assert.equal(decisions.size, 0)
})

test("a fail-open decision is also retained, and hot-load reuse cannot change an uncertain payload", async () => {
  const decisions = new Map()
  const first = await fixture({ cleanup: true, decisions, generate: async () => { throw new Error("Provider refused") } })
  const value = input("append_note", { text: original, _nexus: { invocation_id: "key-two", intent: "invoke" } })
  await first.before(event(value))
  const reloaded = await fixture({ cleanup: true, decisions })
  const recovery = event(input("append_note", { text: original, _nexus: { invocation_id: "key-two", intent: "recover" } }))
  await reloaded.before(recovery)
  assert.equal(recovery.input.params.text, original)
  assert.equal(recovery.input.params._nexus.intent, "recover")
  assert.equal(first.calls.length, 1)
  assert.equal(reloaded.calls.length, 0)
})

test("real cleanup transport uses the active ChatGPT-plan login, one ordinary-Sol Responses POST, no retry and the caller abort signal", async () => {
  const ctx = { integration: { connection: { active: async (provider) => { assert.equal(provider, "openai"); return { id: "active" } },
    resolve: async (connection) => { assert.equal(connection.id, "active"); return { type: "oauth", access: "inert-test-token" } } } } }
  const controller = new AbortController()
  let calls = 0
  const sse = (events) => new Response(events.map((event) => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join(""))
  const send = async (url, request) => {
    calls++
    assert.equal(url, "https://api.openai.com/v1/responses")
    assert.equal(request.signal, controller.signal)
    assert.equal(request.headers.Authorization, "Bearer inert-test-token")
    const body = JSON.parse(request.body)
    assert.equal(body.model, "gpt-6.2-sol", "ordinary Sol, never a Fast tier")
    assert.equal(body.reasoning.effort, "xhigh")
    assert.equal(body.instructions, CLEANUP_INSTRUCTION)
    assert.equal(body.store, false)
    assert.deepEqual(body.tools, [])
    assert.equal(body.input[0].content[0].text, "Whole prompt")
    return sse([{ type: "response.output_text.delta", delta: "Repaired" },
      { type: "response.completed", response: { status: "completed", usage: { total_tokens: 4 },
        output: [{ type: "reasoning" }, { type: "message", content: [{ type: "output_text", text: "Repaired field" }] }] } }])
  }
  const result = await cleanupText(ctx, "Whole prompt", controller.signal, send)
  assert.equal(result.text, "Repaired field")
  assert.equal(calls, 1)
  await assert.rejects(() => cleanupText(ctx, "Whole prompt", controller.signal, async () => { calls++; return new Response("", { status: 429 }) }))
  assert.equal(calls, 2, "one failed HTTP call is never retried")
  await assert.rejects(() => cleanupText(ctx, "Whole prompt", controller.signal,
    async () => sse([{ type: "response.incomplete", response: { status: "incomplete", output: [] } }])), /incomplete/)
  const keyOnly = { integration: { connection: { active: async () => ({ id: "a" }), resolve: async () => ({ type: "key", key: "k" }) } } }
  await assert.rejects(() => cleanupText(keyOnly, "Whole prompt", controller.signal, send), /ChatGPT-plan login/)
  assert.equal(calls, 2, "no request without the plan login")
})

test("actual Python bridge and validator, with Unicode offsets and fenced YAML", async () => {
  const root = mkdtempSync(join(tmpdir(), "runon-test-"))
  try {
    const vocabulary = join(root, "words.json")
    writeFileSync(vocabulary, JSON.stringify(Object.fromEntries("scheduled desktop old byte assertion failure".split(" ").map((word) => [word, 20]))))
    const detector = fileURLToPath(new URL("./runon_detector.py", import.meta.url))
    const run = (payload) => JSON.parse(execFileSync("python3", [detector, "--bridge", "--vocabulary", vocabulary], { input: JSON.stringify(payload), encoding: "utf8", timeout: 5000 }))
    const before = '😀\n```yaml\nrecord: "' + "scheduleddesktop oldbyteassertionfailure ".repeat(20) + '"\n```'
    assert.equal(run({ texts: [before] }).results[0].triggered, true)
    assert.equal(run({ pairs: [[before, before.replaceAll("scheduleddesktop", "scheduled desktop")]] }).valid, true)
    assert.equal(run({ pairs: [["[ap:ABC123]", "[ap:ABC 123]"]] }).valid, false)
    const result = run({ texts: [before], replacements: [{ field: 0, run: "scheduleddesktop", spaced: "scheduled desktop" }] })
    assert.equal(result.valid, true)
    assert.equal(result.texts[0], before.replaceAll("scheduleddesktop", "scheduled desktop"))
    const mixed = run({ texts: [before], replacements: [
      { field: 0, run: "scheduleddesktop", spaced: "scheduled desktop" },
      { field: 0, run: "absent", spaced: "ab sent" },
      { field: 0, run: "[ap:ABC123]", spaced: "[ap:ABC 123]" },
    ] })
    assert.equal(mixed.valid, true)
    assert.deepEqual(mixed.applied, [0])
    assert.deepEqual(mixed.dropped.map((x) => x.index), [1, 2])
    assert.equal(mixed.texts[0], before.replaceAll("scheduleddesktop", "scheduled desktop"))
    const protectedOnly = run({ texts: ["`scheduleddesktop`"], replacements: [{ field: 0, run: "scheduleddesktop", spaced: "scheduled desktop" }] })
    assert.equal(protectedOnly.valid, true)
    assert.equal(protectedOnly.texts[0], "`scheduleddesktop`")
    assert.equal(protectedOnly.dropped.length, 1)
    // The whole-field gate: spaces only, kept in prose, dropped inside hard atoms.
    const gate = run({ full: [
      [before, before.replaceAll("scheduleddesktop", "scheduled desktop")],
      ["see [ap:ABC123] now", "see [ap:ABC 123] now"],
      ["Plain text", "Plain text!"],
      ["Plain text\n", "Plain text"],
    ] }).results
    assert.equal(gate[0].valid, true)
    assert.equal(gate[0].text, before.replaceAll("scheduleddesktop", "scheduled desktop"))
    assert.equal(gate[1].valid, true)
    assert.equal(gate[1].text, "see [ap:ABC123] now", "a space inside a handle is dropped")
    assert.equal(gate[1].dropped, 1)
    assert.deepEqual([gate[2].valid, gate[2].text], [false, "Plain text"], "any non-space change refuses the repair")
    assert.deepEqual([gate[3].valid, gate[3].text], [false, "Plain text\n"], "a lost newline refuses the repair")
  } finally { rmSync(root, { recursive: true, force: true }) }
})

test("the real invocation transport sends the validated payload and keeps it across 404 and hot-load recovery", async () => {
  const stateKey = Symbol.for("opencode-companion.mcp-fetch-timeout")
  const originalFetch = globalThis.fetch, previousState = globalThis[stateKey]
  const root = mkdtempSync(join(tmpdir(), "runon-owner-test-"))
  try {
    const vocabulary = join(root, "words.json")
    writeFileSync(vocabulary, JSON.stringify({ the: 20, check: 20, ran: 20, on: 20, follow: 20 }))
    const detector = fileURLToPath(new URL("./runon_detector.py", import.meta.url))
    const bridge = async (payload) => JSON.parse(execFileSync("python3", [detector, "--bridge", "--vocabulary", vocabulary],
      { input: JSON.stringify(payload), encoding: "utf8", timeout: 5000 }))
    const bad = "The check ran at20:51:35 on main2fad9b4; follow to-do[ap:MC2MWN]."
    const good = "The check ran at 20:51:35 on main 2fad9b4; follow to-do [ap:MC2MWN]."
    for (const capable of [true, false]) for (const stringParams of [false, true]) {
      delete globalThis[stateKey]
      const sent = [], hooks = { "execute.before": [], "execute.after": [] }, decisions = new Map()
      const url = "http://127.0.0.1:18987/mcp", warnings = []
      let calls = 0
      globalThis.fetch = async (_url, init) => {
        const frame = JSON.parse(init.body)
        if (frame.method === "initialize") return Response.json({ jsonrpc: "2.0", id: frame.id, result: {
          ...(capable ? { _meta: { "workflowy-nexus/invocation": { protocol: 1 } } } : {}),
        } }, { headers: { "mcp-session-id": "test-session" } })
        sent.push(frame.params.arguments)
        if (sent.length === 1) return new Response("Session not found", { status: 404 })
        return Response.json({ jsonrpc: "2.0", id: frame.id, result: { content: [{ type: "text", text: "one effect" }] } })
      }
      const ctx = {
        tool: { hook: async (name, callback) => { hooks[name].push(callback) } },
        session: { hook: async () => {}, context: async () => ({ data: [] }) },
        mcp: { transform: async (callback) => callback({ list: () => [["workflowy", { type: "remote", url }]] }) },
      }
      await InvocationPlugin.setup(ctx)
      const capturedFetch = globalThis.fetch
      await capturedFetch(url, { method: "POST", body: JSON.stringify({ jsonrpc: "2.0", id: 0, method: "initialize" }) })
      const options = { cleanup: true, bridge, decisions, alert: async () => {}, warn: (message) => warnings.push(message),
        generate: async () => { calls++; return { text: good } } }
      await setupSafeguard(ctx, options)
      const params = { node_handle: "target", text: bad, separator: "EXACT" }
      const raw = input("append_note", stringParams ? JSON.stringify(params) : params)
      const first = event(raw)
      for (const before of hooks["execute.before"]) await before(first)
      const readParams = (value) => typeof value.params === "string" ? JSON.parse(value.params) : value.params
      const key = readParams(first.input)._nexus.invocation_id
      const owner = globalThis[stateKey].invocations.get(key)
      assert.equal(readParams(first.input).text, good)
      assert.equal(readParams(raw).text, bad, "do not mutate the model's saved input")
      assert.equal(readParams(owner.input).text, good, "the fetch owner must retain the chosen payload, not its old snapshot")
      assert.equal(readParams(owner.input)._nexus, undefined, "the transport alone supplies the current carrier")
      assert.equal(owner.match, JSON.stringify([first.sessionID, first.tool, raw]), "adoption still matches the model's original call")
      const send = (e, id) => capturedFetch(url, { method: "POST",
        headers: { "mcp-protocol-version": "2025-11-25", "mcp-session-id": "test-session" },
        body: JSON.stringify({ jsonrpc: "2.0", id, method: "tools/call", params: { name: e.tool, arguments: e.input } }) })
      assert.equal((await send(first, 1)).status, 404)
      assert.equal((await send(first, 2)).status, 200)
      assert.equal(calls, 1)
      for (const value of sent) {
        assert.equal(readParams(value).text, good)
        assert.equal(readParams(value).separator, "EXACT")
        assert.equal(readParams(value)._nexus?.invocation_id, capable ? key : undefined)
      }
      if (capable) {
        for (const after of hooks["execute.after"]) await after({ ...first, status: "error", error: { message: "SDK lost the answer" } })
        hooks["execute.before"].splice(1)
        hooks["execute.after"].splice(1)
        await setupSafeguard(ctx, { ...options, cleanup: false })
        const recovery = { ...event(raw), messageID: "msg_reissue", id: "call_reissue" }
        for (const before of hooks["execute.before"]) await before(recovery)
        assert.equal(readParams(recovery.input)._nexus.invocation_id, key)
        assert.equal(readParams(recovery.input)._nexus.intent, "recover")
        assert.equal((await send(recovery, 3)).status, 200)
        assert.equal(readParams(sent.at(-1)).text, good)
        assert.equal(readParams(sent.at(-1))._nexus.intent, "recover")
        assert.equal(calls, 1, "recovery and a hot load never run cleanup again")
        for (const after of hooks["execute.after"]) await after({ ...recovery, status: "completed" })
        assert.equal(decisions.size, 0)
      } else {
        for (const after of hooks["execute.after"]) await after({ ...first, status: "completed" })
      }
      assert.equal(globalThis[stateKey].invocations.size, 0)
      assert.equal(warnings.length, 0)
    }
  } finally {
    globalThis.fetch = originalFetch
    if (previousState === undefined) delete globalThis[stateKey]
    else globalThis[stateKey] = previousState
    rmSync(root, { recursive: true, force: true })
  }
})
