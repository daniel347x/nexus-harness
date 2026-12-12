// billing-identity.ts: one model.request hook per credential-dependent provider; each request appends one
// secret-free line (connection type, credential ID, method) and never fails or rejects the request.
import assert from "node:assert/strict"
import test from "node:test"
import { mkdtemp, readFile, readdir, rm, writeFile, mkdir } from "node:fs/promises"
import { join } from "node:path"

async function fixture(t, active) {
  const home = await mkdtemp(join(process.env.TMPDIR || "/tmp", "billing-identity-test."))
  process.env.OC_BILLING_IDENTITY_ROOT = join(home, "billing")
  t.after(() => rm(home, { recursive: true, force: true }))
  const { default: Plugin } = await import(`../plugins/billing-identity.ts?test=${Math.random()}`)
  const inventory = [], lookups = []
  await mkdir(join(home, "billing"), { recursive: true })
  await writeFile(join(home, "billing", "2000-01-01.jsonl"), "{}\n")  // older than the retention: pruned
  await writeFile(join(home, "billing", "notes.txt"), "kept\n")
  const cleanup = await Plugin.setup({
    session: { hook: async (name, fn, filter) => { inventory.push({ name, fn, filter }) } },
    integration: { connection: { active: async (id) => { lookups.push(id); return active(id) } } },
  })
  const hook = (provider) => inventory.find(h => h.filter?.providerID === provider).fn
  const rows = async (count) => {
    const limit = Date.now() + 5000
    while (Date.now() < limit) {
      try {
        const files = (await readdir(join(home, "billing"))).filter(n => /^\d{4}-\d{2}-\d{2}\.jsonl$/.test(n) && n !== "2000-01-01.jsonl")
        const lines = (await Promise.all(files.map(f => readFile(join(home, "billing", f), "utf8")))).join("").trim().split("\n").filter(Boolean)
        if (lines.length >= count) return lines.map(l => JSON.parse(l))
      } catch { /* the asynchronous append has not landed yet */ }
      await new Promise(resolve => setTimeout(resolve, 10))
    }
    assert.fail("billing-identity lines did not arrive")
  }
  return { Plugin, inventory, cleanup, hook, rows, lookups, home }
}

const request = (providerID, extra = {}) => ({
  sessionID: "ses_billing", agent: "quick-opus55-xhigh", kind: "primary", baseURL: "https://example.invalid/v1",
  model: { providerID, id: "model-x", variant: "high" }, headers: { Authorization: "Bearer SECRET_SENTINEL" }, ...extra,
})

test("one model.request hook per credential-dependent provider, no other registration", async t => {
  const f = await fixture(t, () => undefined)
  assert.equal(f.Plugin.id, "opencode-companion.billing-identity")
  assert.deepEqual(f.inventory.map(({ name, filter }) => ({ name, filter })),
    ["openai", "xai", "openrouter", "opencode-go"].map(providerID => ({ name: "model.request", filter: { providerID } })))
  assert.equal(f.cleanup, undefined)
})

test("a request records its provider's active credential ID and method, never a label, header or value", async t => {
  const f = await fixture(t, id => ({ type: "credential", id: id === "xai" ? "cred_grokSub01" : "cred_chatgptWork", label: "dan@example.com",
    method: "oauth", status: { status: "needs_auth", message: "SECRET_SENTINEL" } }))
  const event = request("openai")
  const before = Date.now()
  assert.equal(await f.hook("openai")(event), undefined)
  assert.equal(await f.hook("xai")(request("xai", { kind: "title" })), undefined)
  assert.deepEqual(event.headers, { Authorization: "Bearer SECRET_SENTINEL" })  // the request is untouched
  assert.deepEqual(f.lookups, ["openai", "xai"])
  const [openai, xai] = await f.rows(2)
  assert.ok(openai.observed_at_ms >= before && openai.observed_at_ms <= Date.now())
  assert.deepEqual({ ...openai, observed_at_ms: 0, pid: 0 }, {
    schema: 1, observed_at_ms: 0, session_id: "ses_billing", provider: "openai", model: "openai/model-x#high",
    kind: "primary", agent: "quick-opus55-xhigh", pid: 0, connection: "credential", credential_id: "cred_chatgptWork", method: "oauth",
  })
  assert.equal(xai.credential_id, "cred_grokSub01")
  assert.equal(xai.kind, "title")
  const text = await readFile(join(f.home, "billing", new Date(openai.observed_at_ms).toISOString().slice(0, 10) + ".jsonl"), "utf8")
  assert.ok(!/SECRET_SENTINEL|example\.com|@/.test(text))
  let kept = await readdir(join(f.home, "billing"))
  for (const limit = Date.now() + 5000; kept.includes("2000-01-01.jsonl") && Date.now() < limit;) {
    await new Promise(resolve => setTimeout(resolve, 10))  // setup's prune is asynchronous
    kept = await readdir(join(f.home, "billing"))
  }
  assert.ok(!kept.includes("2000-01-01.jsonl") && kept.includes("notes.txt"))
})

test("environment keys, no connection and a failed lookup are recorded as such and never reject", async t => {
  const answers = {
    openrouter: () => ({ type: "env", name: "OPENROUTER_API_KEY" }),
    "opencode-go": () => undefined,
    xai: () => { throw new Error("SECRET_SENTINEL lookup failed") },
    openai: () => ({ type: "credential", id: "not an id; DROP", method: "oauth" }),
  }
  const f = await fixture(t, id => answers[id]())
  for (const provider of ["openrouter", "opencode-go", "xai", "openai"]) assert.equal(await f.hook(provider)(request(provider)), undefined)
  assert.equal(await f.hook("openai")(null), undefined)  // a malformed event is still not a failure
  const rows = await f.rows(5)
  const byProvider = Object.fromEntries(rows.slice(0, 4).map(r => [r.provider, r]))
  assert.equal(byProvider.openrouter.connection, "env")
  assert.equal(byProvider.openrouter.env_name, "OPENROUTER_API_KEY")
  assert.equal(byProvider["opencode-go"].connection, "none")
  assert.equal(byProvider.xai.connection, "unavailable")
  assert.equal(byProvider.openai.connection, "unusable")
  assert.ok(rows.every(r => !("credential_id" in r) && !JSON.stringify(r).includes("SECRET_SENTINEL")))
})
