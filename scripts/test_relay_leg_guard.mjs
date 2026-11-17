// Offline promise-API hook tests. No server, model launch, process signal or destructive command.
import assert from "node:assert/strict"
import test from "node:test"
import Plugin, { relayScope, setupRelayLegGuard } from "../plugins/relay-leg-guard.ts"

const leg = (row = "IMPL.primary") => ({ id: "ses_leg", metadata: { launcher: "oc_relay", row, kind: "seat", stamp_v: 1 } })
const helper = (id = "ses_helper", parent = "ses_leg") => ({ id, metadata: { kind: "helper", parent_seat: parent } })
const worker = () => ({ id: "ses_worker", metadata: { launcher: "oc_seat.quick", row: "IMPL.primary", kind: "seat" } })

function context(sessions, wrapped = true) {
  const reads = [], hooks = {}
  return { reads, hooks, ctx: {
    session: { get: async ({ sessionID }) => {
      reads.push(sessionID)
      const value = sessions[sessionID]
      if (value instanceof Error) throw value
      return wrapped ? { data: value } : value
    } },
    tool: { hook: async (name, callback) => { hooks[name] = callback } },
  } }
}

test("one plain optional plugin export with the promise-API setup entry point", () => {
  assert.equal(Plugin.id, "opencode-companion.relay-leg-guard")
  assert.equal(Plugin.setup, setupRelayLegGuard)
})

test("flat launch metadata scopes both implementation rows, raw and data-wrapped", async () => {
  for (const row of ["IMPL.primary", "IMPL.step_up"]) for (const wrapped of [false, true]) {
    const f = context({ ses_leg: leg(row) }, wrapped)
    const scope = await relayScope(f.ctx, "ses_leg")
    assert.equal(scope.status, "inside")
    assert.equal(scope.legID, "ses_leg")
    assert.equal(scope.leg.metadata.row, row)
    assert.deepEqual(f.reads, ["ses_leg"])
  }
})

test("the tool hook reads its own session and the transitive parent chain through session.get", async () => {
  const f = context({ ses_leg: leg(), ses_helper: helper(), ses_child: helper("ses_child", "ses_helper") })
  await Plugin.setup(f.ctx)
  await f.hooks["execute.before"]({ tool: "shell", id: "call", sessionID: "ses_child", input: { command: "pwd" } })
  assert.deepEqual(f.reads, ["ses_child", "ses_helper", "ses_leg"])
  const scope = await relayScope(f.ctx, "ses_child")
  assert.deepEqual(scope.lineage, ["ses_child", "ses_helper", "ses_leg"])
})

test("unstamped sessions, ordinary workers, relay auditors and auditors' helpers are outside", async () => {
  const f = context({ ses_plain: { id: "ses_plain" }, ses_worker: worker(),
    ses_finder: { id: "ses_finder", metadata: { launcher: "oc_relay", row: "AUDIT_IMPL.findings" } },
    ses_ruler: { id: "ses_ruler", metadata: { launcher: "oc_relay", row: "AUDIT_IMPL.adjudicator" } },
    ses_helper: helper("ses_helper", "ses_finder") })
  for (const sid of ["ses_plain", "ses_worker", "ses_finder", "ses_ruler", "ses_helper"]) {
    assert.equal((await relayScope(f.ctx, sid)).status, "outside")
  }
})

test("a Claude parent stays outside without a relay-state or cross-backend scope lookup", async () => {
  const f = context({ ses_helper: helper("ses_helper", "cc-parent") })
  assert.equal((await relayScope(f.ctx, "ses_helper")).status, "outside")
  assert.deepEqual(f.reads, ["ses_helper"])
})

test("missing or malformed metadata and a parent cycle are unknown, never inside", async () => {
  for (const sessions of [
    { ses_leg: new Error("Metadata is unavailable") },
    { ses_leg: { id: "ses_leg", metadata: "unreadable" } },
    { ses_leg: { id: "a different session", metadata: leg().metadata } },
    { ses_leg: helper("ses_leg", "ses_helper"), ses_helper: helper("ses_helper", "ses_leg") },
  ]) assert.equal((await relayScope(context(sessions).ctx, "ses_leg")).status, "unknown")
})

test("unrelated tools do not cause metadata reads or argument mutation", async () => {
  const f = context({})
  await Plugin.setup(f.ctx)
  const event = { tool: "read", id: "call", sessionID: "ses_leg", input: { filePath: "/work/file" } }
  const original = structuredClone(event)
  await f.hooks["execute.before"](event)
  assert.deepEqual(event, original)
  assert.deepEqual(f.reads, [])
  await f.hooks["execute.before"](undefined)
})
