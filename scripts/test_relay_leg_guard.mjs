// Offline promise-API hook tests. No server, model launch, process signal or destructive command.
import assert from "node:assert/strict"
import test from "node:test"
import Plugin, { relayScope, serviceRefusal, setupRelayLegGuard } from "../plugins/relay-leg-guard.ts"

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
    permission: { hook: async (name, callback) => { hooks["permission." + name] = callback } },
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

const SERVICES = [
  "opencode service restart", "opencode service stop", "opencode service start",
  "systemctl restart example", "systemctl --user stop example", "systemctl --user start example",
  "claude_restart", "oc_claude_restart.py", "bash scripts/claude_restart.sh",
  "bash scripts/restart_oc_server.sh --activate", "python3 scripts/restart_example.py", "restart_example.ps1",
  "bash scripts/oc.sh claude_restart --warm", "sudo opencode service restart",
  "echo ready; bash -lc 'systemctl --user restart example'",
  "bash -c 'opencode service stop'",
]
const READ_ONLY = [
  "opencode service status", "systemctl --user status example", "systemctl --user status start",
  "kill -0 42", "kill -l", "kill --signal 0 42", "sudo pwd", "npm install example", "curl https://example.invalid",
  "echo 'opencode service restart'", "printf '%s' restart_oc_server.sh",
  "python3 - <<'PY'\nprint('opencode service restart')\nPY",
  "opencode service \"$ACTION\"", "systemctl '$ACTION' example", "echo 'unterminated",
]

async function call(f, sessionID, command, id = "call") {
  const event = { tool: "shell", sessionID, id, messageID: "msg", input: { command } }
  const before = structuredClone(event)
  await f.hooks["execute.before"](event)
  assert.deepEqual(event, before, "the guard never rewrites tool arguments")
  const evaluation = { sessionID, source: { type: "tool", id, messageID: "msg" }, effect: "allow" }
  await f.hooks["permission.evaluate"](evaluation)
  return evaluation
}

test("service lifecycle and restart-script predicates mirror C2's named commands", () => {
  for (const command of SERVICES) {
    const refusal = serviceRefusal(command)
    assert.match(refusal ?? "", /^relay leg guard \(C2\): /, command)
    assert.equal(refusal.split("\n").length, 1)
  }
  for (const command of READ_ONLY) assert.equal(serviceRefusal(command), null, command)
})

test("each service command is refused only in a relay leg and its transitive helpers", async () => {
  const f = context({ ses_leg: leg(), ses_helper: helper(), ses_child: helper("ses_child", "ses_helper"),
    ses_plain: { id: "ses_plain" }, ses_worker: worker(),
    ses_auditor: { id: "ses_auditor", metadata: { launcher: "oc_relay", row: "AUDIT_IMPL.findings" } },
    ses_audit_helper: helper("ses_audit_helper", "ses_auditor"),
    ses_missing: new Error("Metadata is unavailable") })
  await Plugin.setup(f.ctx)
  for (const command of SERVICES) for (const sid of Object.keys({
    ses_leg: 1, ses_helper: 1, ses_child: 1, ses_plain: 0, ses_worker: 0, ses_auditor: 0, ses_audit_helper: 0, ses_missing: 0,
  })) {
    const evaluation = await call(f, sid, command)
    assert.equal(evaluation.effect, ["ses_leg", "ses_helper", "ses_child"].includes(sid) ? "deny" : "allow", sid + ": " + command)
    if (evaluation.effect === "deny") assert.match(evaluation.message, /^relay leg guard \(C2\): /)
    else assert.equal(evaluation.message, undefined)
  }
})

test("read-only and unparsable commands never change the original permission decision", async () => {
  const f = context({ ses_leg: leg() })
  await Plugin.setup(f.ctx)
  for (const command of READ_ONLY) assert.equal((await call(f, "ses_leg", command)).effect, "allow", command)
})

test("a refusal belongs only to its own session and call and is forgotten after completion or cleanup", async () => {
  const f = context({ ses_leg: leg() })
  const cleanup = await Plugin.setup(f.ctx)
  assert.equal((await call(f, "ses_leg", "opencode service restart", "one")).effect, "deny")
  for (const evaluation of [
    { sessionID: "ses_other", source: { type: "tool", id: "one" }, effect: "ask" },
    { sessionID: "ses_leg", source: { type: "tool", id: "two" }, effect: "ask" },
    { sessionID: "ses_leg", source: { type: "other", id: "one" }, effect: "ask" },
  ]) {
    await f.hooks["permission.evaluate"](evaluation)
    assert.equal(evaluation.effect, "ask")
  }
  await f.hooks["execute.after"]({ sessionID: "ses_leg", id: "one" })
  const ended = { sessionID: "ses_leg", source: { type: "tool", id: "one" }, effect: "ask" }
  await f.hooks["permission.evaluate"](ended)
  assert.equal(ended.effect, "ask")
  await call(f, "ses_leg", "opencode service restart", "one")
  cleanup()
  await f.hooks["permission.evaluate"](ended)
  assert.equal(ended.effect, "ask")
})
