// Exercise the entire registration inventory, callback return contract, and immutable owner.json witness.
import assert from "node:assert/strict"
import test from "node:test"
import { copyFile, mkdir, mkdtemp, readFile, readdir, rm, stat, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

const SCRIPTS = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(SCRIPTS, "..")
const EPOCH_SYM = Symbol.for("opencode-companion.stream-native.epoch")
const OBSERVER_SYM = Symbol.for("opencode-companion.stream-native.observer")

async function stageBoundSnapshot(baseDir) {
  const root = join(baseDir, "snapshot")
  await mkdir(join(root, "plugins"), { recursive: true })
  await mkdir(join(root, "config"), { recursive: true })
  for (const dir of ["plugins", "config"]) {
    for (const name of await readdir(join(REPO, dir))) {
      const src = join(REPO, dir, name)
      if ((await stat(src)).isFile()) await copyFile(src, join(root, dir, name))
    }
  }
  await writeFile(
    join(root, ".published-source.json"),
    JSON.stringify({
      schema: 1,
      repository: "opencode-companion",
      remote: "origin",
      branch: "main",
      root: resolve(root),
      checkout: REPO,
      commit: "a".repeat(40),
      tree: "b".repeat(40),
      mode: "published",
    }),
  )
  return root
}

async function fixture(t, { root, witnessOptions, keepEpoch = false } = {}) {
  if (!keepEpoch) delete globalThis[EPOCH_SYM]
  delete globalThis[OBSERVER_SYM]
  const home = root || await mkdtemp(join(process.env.TMPDIR || tmpdir(), "stall-plugin-test."))
  const snap = await stageBoundSnapshot(home)
  const nativeRoot = join(home, "native")
  const tapUrl = pathToFileURL(join(snap, "plugins", "openai-usage-tap.ts")).href
  const mod = await import(`${tapUrl}?test=${Math.random()}`)
  const Plugin = mod.default
  const queued = [], waiting = []
  let closed = 0, subscriptions = 0, lookup = 0
  const iterator = {
    next() { return queued.length ? Promise.resolve({ value: queued.shift(), done: false }) : new Promise(resolve => waiting.push(resolve)) },
    return() { closed++; while (waiting.length) waiting.shift()({ done: true }); return Promise.resolve({ done: true }) },
  }
  const inventory = []
  const cleanup = await mod.setupOpenAIUsageTap({
    rpc: { async register(definition, handlers) {
      assert.deepEqual(definition.methods, {})
      assert.deepEqual(handlers, {})
      return { events: { async emit(name, data) {
        const event = { id: "rpc_single_boundary", type: `rpc.${definition.id}.${name}`, created: 1001, data }
        if (waiting.length) waiting.shift()({ done: false, value: event }); else queued.push(event)
      } }, async dispose() {} }
    } },
    session: {
      hook: async (name, fn, filter) => { inventory.push({ name, fn, filter }) },
      get: async () => { lookup++; return { data: { model: { providerID: "openai" } } } },
    },
    event: { subscribe(options) {
      subscriptions++
      options.signal.addEventListener("abort", () => { void iterator.return() })
      return { [Symbol.asyncIterator]: () => iterator }
    } },
  }, { nativeRoot, witnessOptions })
  t.after(async () => {
    await cleanup?.()
    if (!witnessOptions && typeof cleanup === "function") {
      await result.rows(rows => rows.some(r => r.type === "observation.generation.retired"))
    }
    delete globalThis[OBSERVER_SYM]
    if (!root) await rm(home, { recursive: true, force: true })
  })
  const result = {
    Plugin, mod, inventory, cleanup, home, nativeRoot,
    get closed() { return closed },
    get lookup() { return lookup },
    get subscriptions() { return subscriptions },
    push(event) { if (waiting.length) waiting.shift()({ done: false, value: event }); else queued.push(event) },
    async epochDir() {
      const epochs = await readdir(nativeRoot)
      assert.equal(epochs.length, 1)
      return { epoch: epochs[0], dir: join(nativeRoot, epochs[0]) }
    },
    async owner() {
      const { dir } = await result.epochDir()
      return JSON.parse(await readFile(join(dir, "owner.json"), "utf8"))
    },
    async rows(wanted) {
      const limit = Date.now() + 5000
      while (Date.now() < limit) {
        try {
          const epoch = (await readdir(nativeRoot))[0]
          const files = (await readdir(join(nativeRoot, epoch))).filter(name => name.endsWith(".jsonl")).sort()
          const rows = []
          for (const gen of files) {
            const text = (await readFile(join(nativeRoot, epoch, gen), "utf8")).trim()
            if (text) for (const line of text.split("\n")) rows.push(JSON.parse(line))
          }
          if (wanted(rows)) return rows
        } catch { /* incomplete asynchronous write, not a work policy */ }
        await new Promise(resolve => setTimeout(resolve, 10))
      }
      assert.fail("native scalar fixture did not arrive")
    },
  }
  return result
}

function event(seq, type, data) {
  return { id: `evt_${seq}`, type, created: 1000 + seq, durable: { aggregateID: "ses_test", seq },
    data: { sessionID: "ses_test", assistantMessageID: "msg_test", ...data },
    metadata: { never: "SECRET_SENTINEL" } }
}

test("one model.request registration, one scoped subscription, no response ownership or callback Promise", async t => {
  const f = await fixture(t)
  assert.equal(f.Plugin.id, "opencode-companion.openai-usage-tap")
  assert.deepEqual(f.inventory.map(({ name, filter }) => ({ name, filter })), [{ name: "model.request", filter: { providerID: "openai" } }])
  assert.equal(f.subscriptions, 1)
  assert.equal(typeof f.cleanup, "function")
  const model = { providerID: "openai", id: "gpt-test", variant: "xhigh" }
  const headers = { "session-id": "cache-parent", Authorization: "synthetic" }
  const e = { model, baseURL: "http://127.0.0.1:4097/openai/v1", headers, sessionID: "ses_test", agent: "test", kind: "primary" }
  for (const key of ["request", "response", "body"]) Object.defineProperty(e, key, { get() { throw Error("must never inspect a body") } })
  const result = f.inventory[0].fn(e)
  assert.equal(result, undefined)
  assert.equal(e.headers, headers)
  assert.equal(e.model, model)
  assert.equal(headers["session-id"], "cache-parent")
  assert.equal(headers.Authorization, "synthetic")
  assert.equal(headers["x-oc-observe-schema"], "2")
  assert.equal(headers["x-oc-observe-model"], "openai/gpt-test#xhigh")
  assert.equal(headers["x-oc-observe-kind"], "primary")
  assert.match(headers["x-oc-observe-plugin-hash"], /^[a-f0-9]{64}$/)
  const call = headers["x-oc-observe-call-id"]
  f.inventory[0].fn(e)
  assert.notEqual(headers["x-oc-observe-call-id"], call)
  assert.equal(f.lookup, 0, "the model hook must perform no I/O")
  await f.cleanup()
  assert.ok(f.closed)
})

test("direct/external/wrong-port/wrong-route and unrelated-provider traffic is untouched", async t => {
  const f = await fixture(t)
  for (const [providerID, baseURL] of [["openai", undefined], ["openai", "https://api.openai.com/v1"],
    ["openai", "http://example.com:4097/openai/v1"], ["openai", "http://127.0.0.1:49992/openai/v1"],
    ["openai", "http://127.0.0.1:4097/openrouter/v1"], ["openrouter", "http://127.0.0.1:4097/openai/v1"]]) {
    const e = { model: { providerID, id: "test" }, baseURL, headers: { keep: "unchanged" } }
    const before = structuredClone(e)
    assert.equal(f.inventory[0].fn(e), undefined)
    assert.deepEqual(e, before)
  }
})

test("native fact whitelist strips text, arguments, results, arbitrary states and error messages before disk", async t => {
  const f = await fixture(t)
  f.push(event(1, "session.step.started", { agent: "test", model: { providerID: "openai", id: "gpt-test" }, started: 999 }))
  f.push(event(2, "session.reasoning.started", { state: { itemId: "rs_test", reasoningEncryptedContent: "SECRET_SENTINEL" } }))
  f.push(event(3, "session.tool.input.started", { id: "call_test", name: "never-retained" }))
  f.push(event(4, "session.tool.called", { id: "call_test", input: { text: "SECRET_SENTINEL" }, state: { itemId: "fc_test", private: "SECRET_SENTINEL" } }))
  f.push(event(5, "session.tool.success", { id: "call_test", content: [{ text: "SECRET_SENTINEL" }], metadata: { secret: "SECRET_SENTINEL" } }))
  f.push(event(6, "session.step.streamed", {}))
  f.push(event(7, "session.step.failed", { error: { message: "SECRET_SENTINEL" }, providerState: { responseId: "resp_test", secret: "SECRET_SENTINEL" } }))
  f.push(event(8, "session.execution.failed", { error: { message: "SECRET_SENTINEL" } }))
  const rows = await f.rows(rows => rows.some(r => r.type === "session.execution.failed"))
  assert.equal(rows.length, 9)
  assert.doesNotMatch(JSON.stringify(rows), /SECRET_SENTINEL|never-retained|reasoningEncryptedContent/)
  assert.deepEqual(rows.map(r => r.observation_seq), [1, 2, 3, 4, 5, 6, 7, 8, 9])
  assert.equal(rows.find(r => r.type === "session.tool.input.started").provider_call_id, "call_test")
  assert.equal(rows.find(r => r.type === "session.reasoning.started").item_id, "rs_test")
  assert.equal(rows.find(r => r.type === "session.step.failed").response_id, "resp_test")
  assert.ok(rows.every(r => r.schema === 2 && r.native_epoch && r.plugin_generation && r.source === "native"))
  f.push(event(9, "session.step.started", { model: { providerID: "openrouter", id: "other" } }))
  f.push(event(10, "session.tool.called", { id: "foreign" }))
  await f.cleanup()
})

test("OpenCode 2.2's native field carries item and response ids, still scalar-only", async t => {
  const f = await fixture(t)
  f.push(event(1, "session.step.started", { agent: "test", model: { providerID: "openai", id: "gpt-test" }, started: 999 }))
  f.push(event(2, "session.reasoning.started", { native: { itemId: "rs_native", reasoningEncryptedContent: "SECRET_SENTINEL" } }))
  f.push(event(3, "session.tool.called", { id: "call_native", input: { text: "SECRET_SENTINEL" }, native: { itemId: "fc_native" } }))
  f.push(event(4, "session.text.ended", { text: "SECRET_SENTINEL", native: { itemId: "msg_native" } }))
  f.push(event(5, "session.step.ended", { native: { responseId: "resp_native", secret: "SECRET_SENTINEL" } }))
  f.push(event(6, "session.execution.succeeded", {}))
  const rows = await f.rows(rows => rows.some(r => r.type === "session.execution.succeeded"))
  assert.doesNotMatch(JSON.stringify(rows), /SECRET_SENTINEL|reasoningEncryptedContent/)
  assert.equal(rows.find(r => r.type === "session.reasoning.started").item_id, "rs_native")
  assert.equal(rows.find(r => r.type === "session.tool.called").item_id, "fc_native")
  assert.equal(rows.find(r => r.type === "session.text.ended").item_id, "msg_native")
  assert.equal(rows.find(r => r.type === "session.step.ended").response_id, "resp_native")
  await f.cleanup()
})

test("gap, reused assistant generations, and zero ctx.session.get hot-load lookup", async t => {
  const f = await fixture(t)
  f.push(event(1, "session.step.started", { model: { providerID: "openai", id: "test" } }))
  f.push(event(3, "session.step.streamed", {}))
  f.push(event(4, "session.step.started", { model: { providerID: "openai", id: "test" } }))
  const rows = await f.rows(rows => rows.filter(r => r.type === "session.step.started").length === 2)
  assert.equal(rows.filter(r => r.type === "observation.generation.gap").length, 1)
  assert.deepEqual(rows.filter(r => r.type === "session.step.started").map(r => r.event_id), ["evt_1", "evt_4"])
  assert.equal(f.lookup, 0, "observer must never perform ctx.session.get hot-load recovery lookups")
  await f.cleanup()
})

test("immutable <nativeEpoch>/owner.json carries exact I-9 witness before first .jsonl append and never overwrites", async t => {
  const home = await mkdtemp(join(process.env.TMPDIR || tmpdir(), "tap-owner-test."))
  try {
    const f1 = await fixture(t, { root: home })
    const rows1 = await f1.rows(rows => rows.some(r => r.type === "observation.generation.started"))
    assert.equal(rows1.length, 1)

    const { epoch, dir } = await f1.epochDir()
    const ownerPath = join(dir, "owner.json")
    const owner1 = await f1.owner()
    const stat1 = await stat(ownerPath)
    const expected = await f1.mod.captureProcessWitness()

    assert.equal(owner1.schema, 1)
    assert.equal(owner1.native_epoch, epoch)
    assert.equal(owner1.pid, process.pid)
    assert.equal(owner1.pid_start, expected.pid_start)
    assert.equal(Number.isSafeInteger(owner1.pid_start) && owner1.pid_start >= 0, true)
    assert.equal(owner1.boot_id, expected.boot_id)
    assert.ok(typeof owner1.created_at === "string" && owner1.created_at.endsWith("Z"))

    await f1.cleanup()
    await f1.rows(rows => rows.some(r => r.type === "observation.generation.retired"))

    // A fresh generation in the same process & epoch must NOT overwrite existing immutable owner.json.
    const f2 = await fixture(t, { root: home, keepEpoch: true })
    await f2.rows(rows => rows.filter(r => r.type === "observation.generation.started").length === 2)
    const owner2 = await f2.owner()
    const stat2 = await stat(ownerPath)
    assert.deepEqual(owner2, owner1)
    assert.equal(stat2.ino, stat1.ino)
    await f2.cleanup()
    await f2.rows(rows => rows.filter(r => r.type === "observation.generation.retired").length === 2)
  } finally {
    t.after(async () => { await rm(home, { recursive: true, force: true }) })
  }
})

test("witness capture failure enters writer_error and appends zero .jsonl rows without owner.json", async t => {
  const errors = []
  const origError = console.error
  console.error = text => errors.push(JSON.parse(text))
  t.after(() => { console.error = origError })

  const home = await mkdtemp(join(process.env.TMPDIR || tmpdir(), "tap-bad-witness-"))
  t.after(async () => { await rm(home, { recursive: true, force: true }) })
  const f = await fixture(t, {
    root: home,
    witnessOptions: { procStatPath: join(home, "nonexistent-stat"), bootIdPath: join(home, "nonexistent-boot") },
  })
  const limit = Date.now() + 3000
  while (Date.now() < limit && !errors.length) {
    await new Promise(resolve => setTimeout(resolve, 10))
  }
  assert.equal(errors.length, 1)
  assert.equal(errors[0].coverage_code, "native_writer_error")
  const e = { model: { providerID: "openai", id: "gpt-test" }, baseURL: "http://127.0.0.1:4097/openai/v1", headers: {}, sessionID: "ses_w", agent: "test", kind: "primary" }
  f.inventory[0].fn(e)
  assert.equal(e.headers["x-oc-observe-native-state"], "writer_error")
  const epochDirs = await readdir(f.nativeRoot)
  if (epochDirs.length) {
    const entries = await readdir(join(f.nativeRoot, epochDirs[0]))
    assert.deepEqual(entries.filter(n => n.endsWith(".jsonl")), [])
    assert.ok(!entries.includes("owner.json"))
  }
  await f.cleanup()
})
