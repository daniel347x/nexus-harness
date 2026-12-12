// anthropic-cache-role.ts: stamps the typed lifetime class from session metadata on proxied Anthropic requests;
// never caches "base" or absent metadata, never touches a direct URL, and fails open on a session.get error.
import assert from "node:assert/strict"
import test from "node:test"

const mod = await import(`../plugins/anthropic-cache-role.ts?test=${Math.random()}`)
const { applyAnthropicCacheRole, proxyRoute, resetLifetimeClassCache, LIFETIME_CLASS_HEADER } = mod

const sessions = new Map()
let getCount = 0

function fixture() {
  return {
    session: {
      hook: async () => {},
      get: async ({ sessionID }) => {
        getCount += 1
        if (sessionID === "ses_err") throw new Error("simulated session.get failure")
        return { data: sessions.get(sessionID) }
      },
    },
  }
}

function event(sessionID, agent = "conductor", baseURL = "http://127.0.0.1:4097/v1") {
  return {
    sessionID, agent, baseURL,
    model: { providerID: "anthropic", id: "claude-opus-5-5" },
    headers: {},
  }
}

const header = (e) => e.headers[LIFETIME_CLASS_HEADER]

test("the header name is the wire contract's lifetime-class header", () => {
  assert.equal(LIFETIME_CLASS_HEADER, "x-oc-lifetime-class")
})

test("stamps a stamped job fork and a stamped manager session", async () => {
  resetLifetimeClassCache()
  sessions.set("ses_mfork", { metadata: { lifetime_class: "job" } })
  sessions.set("ses_mquick", { metadata: { lifetime_class: "manager" } })
  const ctx = fixture()

  const fork = event("ses_mfork", "manager")
  await applyAnthropicCacheRole(fork, ctx)
  assert.equal(header(fork), "job")

  const quick = event("ses_mquick", "manager-quick")
  await applyAnthropicCacheRole(quick, ctx)
  assert.equal(header(quick), "manager")
})

test("never caches base, so warm-base promotion flips on the very next turn", async () => {
  resetLifetimeClassCache()
  sessions.set("ses_warm", { metadata: { lifetime_class: "base" } })
  const ctx = fixture()

  const first = event("ses_warm", "conductor")
  await applyAnthropicCacheRole(first, ctx)
  assert.equal(header(first), "base")

  sessions.set("ses_warm", { metadata: { lifetime_class: "conductor" } })
  const second = event("ses_warm", "conductor")
  await applyAnthropicCacheRole(second, ctx)
  assert.equal(header(second), "conductor")
  const getsAfterSecond = getCount

  const third = event("ses_warm", "conductor")
  await applyAnthropicCacheRole(third, ctx)
  assert.equal(header(third), "conductor")
  assert.equal(getCount, getsAfterSecond)
})

test("absent metadata uses the unstamped agent fallback and is never cached", async () => {
  resetLifetimeClassCache()
  sessions.set("ses_unstamped", { metadata: {} })
  const ctx = fixture()

  const first = event("ses_unstamped", "manager")
  await applyAnthropicCacheRole(first, ctx)
  assert.equal(header(first), "manager")

  sessions.set("ses_unstamped", { metadata: { lifetime_class: "job" } })
  const second = event("ses_unstamped", "manager")
  await applyAnthropicCacheRole(second, ctx)
  assert.equal(header(second), "job")
})

test("a direct provider URL is untouched and never read", async () => {
  resetLifetimeClassCache()
  const before = getCount
  const direct = event("ses_mfork", "manager", "https://api.anthropic.com/v1")
  await applyAnthropicCacheRole(direct, fixture())
  assert.deepEqual(direct.headers, {})
  assert.equal(getCount, before)
  assert.equal(proxyRoute("http://localhost:4097/v1"), true)
  assert.equal(proxyRoute("https://api.anthropic.com/v1"), false)
})

test("a session.get error fails open with no header and no throw", async () => {
  resetLifetimeClassCache()
  const failed = event("ses_err", "quick-opus55-high")
  await applyAnthropicCacheRole(failed, fixture())
  assert.deepEqual(failed.headers, {})
})

test("registers exactly the metadata-only model.request hook for anthropic, carrying ctx", async () => {
  resetLifetimeClassCache()
  sessions.set("ses_hooked", { metadata: { lifetime_class: "standing" } })
  const calls = []
  const ctx = fixture()
  ctx.session.hook = async (...args) => { calls.push(args) }
  await mod.default.setup(ctx)
  assert.equal(calls.length, 1)
  assert.equal(calls[0][0], "model.request")
  assert.deepEqual(calls[0][2], { providerID: "anthropic" })
  assert.equal(typeof calls[0][1], "function")

  const hooked = event("ses_hooked", "manager")
  await calls[0][1](hooked)
  assert.equal(header(hooked), "standing")
})
