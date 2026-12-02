// Offline promise-API hook tests. No server, model launch, process signal or destructive command.
import assert from "node:assert/strict"
import test from "node:test"
import { mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import Plugin, { commandRefusal, relayRoots, relayScope, resolvePath, serviceRefusal, ShellOwners, setupRelayLegGuard } from "../plugins/relay-leg-guard.ts"

const leg = (row = "IMPL.primary") => ({ id: "ses_leg", metadata: { launcher: "oc_relay", row, kind: "seat", stamp_v: 1 } })
const helper = (id = "ses_helper", parent = "ses_leg") => ({ id, metadata: { kind: "helper", parent_seat: parent } })
const worker = () => ({ id: "ses_worker", metadata: { launcher: "oc_seat.quick", row: "IMPL.primary", kind: "seat" } })

function feed() {
  const queued = []
  let pending, closed = false
  return {
    push(value) { if (pending) { const resolve = pending; pending = undefined; resolve({ value, done: false }) } else queued.push(value) },
    close() { closed = true; pending?.({ done: true }); pending = undefined },
    fail(error) { queued.push({ failure: error }); pending?.({ value: queued.shift(), done: false }); pending = undefined },
    [Symbol.asyncIterator]() {
      return {
        next: async () => {
          if (queued.length) return { value: queued.shift(), done: false }
          if (closed) return { done: true }
          return new Promise((resolve) => { pending = resolve })
        },
        return: async () => { this.close(); return { done: true } },
      }
    },
  }
}

function context(sessions, wrapped = true, directory = "/work/tree") {
  const reads = [], hooks = {}
  const events = feed(), signals = []
  return { reads, hooks, events, signals, ctx: {
    location: { directory },
    session: { get: async ({ sessionID }) => {
      reads.push(sessionID)
      const value = sessions[sessionID]
      if (value instanceof Error) throw value
      return wrapped ? { data: value } : value
    } },
    tool: { hook: async (name, callback) => { hooks[name] = callback } },
    permission: { hook: async (name, callback) => { hooks["permission." + name] = callback } },
    event: { subscribe: ({ signal, types }) => {
      signals.push(signal)
      assert.deepEqual(types, ["shell.created", "shell.exited", "shell.deleted"])
      signal.addEventListener("abort", () => events.close(), { once: true })
      return { async *[Symbol.asyncIterator]() {
        for await (const event of events) {
          if (event?.failure) throw event.failure
          yield event
        }
      } }
    } },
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

async function call(f, sessionID, command, id = "call", extra = {}) {
  const event = { tool: "shell", sessionID, id, messageID: "msg", input: { command, ...extra } }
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

const ROOTS = { worktree: "/work/tree", scratch: "/scratch/program" }
const tick = () => new Promise((resolve) => setImmediate(resolve))
const nativeShell = (pid, sessionID, id = "sh_" + pid, started = 1) => ({
  type: "shell.created", data: { info: { id, status: "running", pid, metadata: { sessionID }, time: { started } } },
})
const ROOT_CASES = [
  ["rm -rf ./temporary", false], ["rm -r -f /scratch/program/cache", false], ["rm --recursive --force /outside", true],
  ["rm -rf ../../outside", true], ["rm -rf /work/tree-other", true], ["rm -r /outside", true], ["rm -R /outside", true], ["rm -r ./temporary", false], ["rm -f /outside", false],
  ["git reset --hard HEAD", true], ["git reset --soft HEAD", false], ["git push --force origin topic", true],
  ["git push --force-with-lease origin topic", true], ["git push origin +HEAD:topic", true], ["git push origin topic", false],
  ["git -C /outside branch -D old", true], ["git -C/work/tree branch -D old", false], ["git branch -D old", false],
  ["git --work-tree /outside branch -d old", true], ["git -C /outside push origin --delete old", true],
  ["git push origin --delete old", false], ["cd /outside; rm -rf relative", true],
  ["bash -c 'rm -rf /outside'", true], ["(cd /outside; pwd); rm -rf temporary", false],
  ["false && cd /outside; rm -rf temporary", false], ["rm -rf \"$TARGET\"", false],
  ["rm -rf /work/*", false], ["cd /work/*; rm -rf temporary", false],
  ["git -C /work/* branch -D old", false], ["rm -rf '/outside/*'", true],
  ["echo 'rm -rf /outside'", false], ["python3 - <<'PY'\nprint('rm -rf /outside')\nPY", false],
  ["rm -rf 'unfinished", false],
]

test("root and git predicates match the named C2 operations, never a broader command vocabulary", async () => {
  for (const [command, denied] of ROOT_CASES) {
    const result = await commandRefusal({ command }, "/work/tree", { roots: async () => ROOTS, owner: async () => "unknown" })
    assert.equal(Boolean(result), denied, command)
    if (result) assert.equal(result.split("\n").length, 1)
  }
})

test("the live starting directory and explicit relative workdir or cwd are actual native facts", async () => {
  const f = context({ ses_leg: leg() }, true, "/work/quick")
  await Plugin.setup(f.ctx, { roots: async () => ROOTS })
  assert.equal((await call(f, "ses_leg", "rm -rf relative")).effect, "deny")
  assert.equal((await call(f, "ses_leg", "rm -rf relative", "inside", { workdir: "../tree" })).effect, "allow")
  assert.equal((await call(f, "ses_leg", "rm -rf relative", "cwd", { cwd: "/work/tree" })).effect, "allow")
  assert.equal((await call(f, "ses_leg", "git branch -D old", "branch")).effect, "deny")
  const facts = { roots: async () => ROOTS, owner: async () => "unknown" }
  assert.equal(await commandRefusal({ command: "rm -rf relative" }, undefined, facts), null)
  assert.ok(await commandRefusal({ command: "rm -rf /outside" }, undefined, facts))
})

test("root facts come only from a positively scoped leg's state or its own attempts", async () => {
  const scope = await relayScope(context({ ses_leg: leg() }).ctx, "ses_leg")
  for (const legs of [[{ session: "ses_leg" }], [{ own_sessions: ["ses_leg"] }], [{ attempts: [{ session: "ses_leg" }] }]]) {
    const io = { readdir: async () => ["ONE.json"], readFile: async () => JSON.stringify({ legs, options: ROOTS }) }
    assert.deepEqual(await relayRoots(scope, "/state", io), ROOTS)
  }
  const cases = [
    { readdir: async () => { throw new Error("No state directory") } },
    { readdir: async () => ["ONE.json"], readFile: async () => "{unreadable" },
    { readdir: async () => ["ONE.json"], readFile: async () => JSON.stringify({ legs: [{ session: "other" }], options: ROOTS }) },
    { readdir: async () => ["ONE.json"], readFile: async () => JSON.stringify({ legs: [{ session: "ses_leg" }], options: {} }) },
    { readdir: async () => ["ONE.json", "TWO.json"], readFile: async () => JSON.stringify({ legs: [{ session: "ses_leg" }], options: ROOTS }) },
  ]
  for (const io of cases) assert.equal(await relayRoots(scope, "/state", io), null)
  assert.equal(await relayRoots({ status: "outside" }, "/state", { readdir: async () => assert.fail("Scope must not come from state") }), null)
})

test("missing roots allow dependent rules but never disable a known service, reset or forced-push rule", async () => {
  const facts = { roots: async () => { throw new Error("State is unavailable") }, owner: async () => "unknown" }
  for (const command of ["rm -rf /outside", "git -C /outside branch -D old"]) {
    assert.equal(await commandRefusal({ command }, "/work/tree", facts), null)
  }
  for (const command of ["git reset --hard", "git push --force", "opencode service restart"]) {
    assert.ok(await commandRefusal({ command }, "/work/tree", facts))
  }
})

test("path resolution and the real state reader handle Windows paths, symlinks before .. and uncertain links", async (t) => {
  const scratch = "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/relay-series"
  const root = mkdtempSync(join(scratch, "r4-test-"))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  for (const folder of ["work", "external/nested", "scratch", "state"]) mkdirSync(join(root, folder), { recursive: true })
  symlinkSync(join(root, "external/nested"), join(root, "work/link"))
  symlinkSync("loop", join(root, "work/loop"))
  assert.equal(resolvePath("E:\\folder\\..\\target", null), "/mnt/e/target")
  assert.equal(resolvePath("link/../victim", join(root, "work")), join(root, "external/victim"))
  assert.equal(resolvePath("loop/file", join(root, "work")), null)
  const options = { worktree: join(root, "work"), scratch: join(root, "scratch") }
  writeFileSync(join(root, "state/ONE.json"), JSON.stringify({ legs: [{ session: "ses_leg" }], options }))
  const scope = await relayScope(context({ ses_leg: leg() }).ctx, "ses_leg")
  assert.deepEqual(await relayRoots(scope, join(root, "state")), options)
  assert.ok(await commandRefusal({ command: "rm -rf link/../victim" }, options.worktree, {
    roots: async () => options, owner: async () => "unknown",
  }))
})

test("every path rule is refused in a leg and helper only, with no root lookup for ordinary or audit sessions", async () => {
  const f = context({ ses_leg: leg(), ses_helper: helper(), ses_worker: worker(),
    ses_auditor: { id: "ses_auditor", metadata: { launcher: "oc_relay", row: "AUDIT_IMPL.adjudicator" } },
    ses_audit_helper: helper("ses_audit_helper", "ses_auditor"), ses_unknown: new Error("No metadata") })
  const rootsFor = []
  await Plugin.setup(f.ctx, { roots: async (scope) => { rootsFor.push(scope.legID); return ROOTS } })
  for (const [command, denied] of ROOT_CASES) {
    for (const sid of ["ses_leg", "ses_helper"]) assert.equal((await call(f, sid, command)).effect, denied ? "deny" : "allow", sid + ": " + command)
    const before = rootsFor.length
    for (const sid of ["ses_worker", "ses_auditor", "ses_audit_helper", "ses_unknown"]) assert.equal((await call(f, sid, command)).effect, "allow")
    assert.equal(rootsFor.length, before, "a state read never scopes an outside session in")
  }
})

test("native PID ownership allows the leg, siblings and own attempts and refuses a positively external owner", async () => {
  const current = leg()
  current.metadata.socket = "[ap:LEG]"
  const f = context({ ses_leg: current, ses_helper: helper(),
    ses_sibling: helper("ses_sibling"), ses_worker: worker(),
    ses_attempt: { id: "ses_attempt", metadata: { ...current.metadata } },
    ses_other_leg: { id: "ses_other_leg", metadata: { ...current.metadata, socket: "[ap:OTHER]" } },
    ses_unknown: new Error("The owner session cannot be read") })
  await Plugin.setup(f.ctx, { roots: async () => ROOTS })
  for (const [pid, sid] of [[11, "ses_leg"], [12, "ses_helper"], [13, "ses_sibling"], [14, "ses_attempt"],
    [15, "ses_worker"], [16, "ses_other_leg"], [17, "ses_unknown"]]) f.events.push(nativeShell(pid, sid))
  await tick()
  for (const pid of [11, 12, 13, 14, 17, 99]) assert.equal((await call(f, "ses_helper", "kill " + pid)).effect, "allow")
  for (const pid of [15, 16]) assert.equal((await call(f, "ses_helper", "kill -9 " + pid)).effect, "deny")
  for (const command of ["kill -0 15", "kill --signal 0 15", "kill --signal=0 15", "kill -l 15", "pkill example", "killall example"]) {
    assert.equal((await call(f, "ses_helper", command)).effect, "allow", command)
  }
  assert.equal((await call(f, "ses_worker", "kill 11")).effect, "allow")
})

test("native exit, deletion, reconnect, malformed provenance and a later PID reuse are not stale ownership", () => {
  const owners = new ShellOwners()
  owners.accept(nativeShell(10, "ses_worker", "sh_old", 1))
  assert.equal(owners.get(10, 2).sessionID, "ses_worker")
  owners.accept({ type: "shell.exited", data: { id: "sh_old" } })
  assert.equal(owners.get(10, 2), undefined)
  owners.accept(nativeShell(10, "ses_worker", "sh_old", 1))
  owners.accept(nativeShell(10, "ses_leg", "sh_new", 3))
  owners.accept({ type: "shell.deleted", data: { id: "sh_old" } })
  assert.equal(owners.get(10, 4).sessionID, "ses_leg")
  assert.equal(owners.get(10, 2), undefined)
  owners.accept({ type: "server.connected" })
  assert.equal(owners.get(10, 4), undefined)
  owners.accept({ type: "shell.created", data: { info: { pid: 10, metadata: {}, time: { started: 1 } } } })
  assert.equal(owners.get(10, 4), undefined)
})

test("event failure and plugin cleanup clear ownership without blocking any call or starting a retry", async () => {
  const f = context({ ses_leg: leg(), ses_worker: worker() })
  const cleanup = await Plugin.setup(f.ctx)
  f.events.push(nativeShell(20, "ses_worker"))
  await tick()
  assert.equal((await call(f, "ses_leg", "kill 20")).effect, "deny")
  f.events.fail(new Error("The native event stream failed"))
  await tick()
  assert.equal((await call(f, "ses_leg", "kill 20")).effect, "allow")
  assert.equal((await call(f, "ses_leg", "opencode service restart")).effect, "deny")
  cleanup()
  assert.equal(f.signals.length, 1)
  assert.equal(f.signals[0].aborted, true)
})
