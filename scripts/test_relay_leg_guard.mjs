// Effect-native relay-leg guard tests (Desk D-642 (2) I-15 relayScope + U3H-T1 direct /proc kill check).
// Runs strictly in tmpdir with zero live server, model launch, process signal, Room DB, or destructive command.
import assert from "node:assert/strict"
import test, { after } from "node:test"
import { copyFileSync, mkdtempSync, mkdirSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs"
import { registerHooks } from "node:module"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const SCRIPTS = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(SCRIPTS, "..")

// Minimal test-only Effect 4.1.0 & @opencode/plugin/effect runtime harness (shadows no repository module).
const effectSource = `
class FiberInterrupted extends Error { constructor() { super("interrupted"); this.name = "FiberInterrupted" } }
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
  tryPromise: ({ try: fn, catch: onErr }) => make((rt) =>
    Promise.resolve().then(() => fn(rt.signal)).catch((e) => Promise.reject(onErr ? onErr(e) : e)),
  ),
  map: (fn) => (eff) => make(async (rt) => fn(await eff.run(rt))),
  flatMap: (fn) => (eff) => make(async (rt) => (await fn(await eff.run(rt))).run(rt)),
  catch: (fn) => (eff) => make(async (rt) => {
    try {
      return await eff.run(rt)
    } catch (err) {
      if (err instanceof FiberInterrupted) throw err
      return await fn(err).run(rt)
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
    const resource = await acquire.run({ ...rt, signal: new AbortController().signal })
    rt.finalizers.push(() => release(resource).run({ ...rt, signal: new AbortController().signal, finalizers: [] }))
    return resource
  }),
  scoped: (eff) => make(async (rt) => {
    const finalizers = []
    try {
      return await eff.run({ ...rt, finalizers })
    } finally {
      for (let i = finalizers.length - 1; i >= 0; i--) await finalizers[i]()
    }
  }),
  gen: (fn) => make(async (rt) => {
    const gen = fn()
    let step = gen.next()
    while (!step.done) {
      if (rt.signal?.aborted && !rt.uninterruptible) throw new FiberInterrupted()
      const yielded = step.value
      const val = yielded && yielded._eff ? await yielded.run(rt) : await yielded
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

function stageBoundSnapshot() {
  const root = mkdtempSync(join(tmpdir(), "relay-leg-guard-snapshot-"))
  mkdirSync(join(root, "plugins"), { recursive: true })
  mkdirSync(join(root, "config"), { recursive: true })
  for (const name of readdirSync(join(REPO, "plugins"))) {
    const src = join(REPO, "plugins", name)
    if (statSync(src).isFile()) copyFileSync(src, join(root, "plugins", name))
  }
  for (const name of readdirSync(join(REPO, "config"))) {
    const src = join(REPO, "config", name)
    if (statSync(src).isFile()) copyFileSync(src, join(root, "config", name))
  }
  symlinkSync(join(REPO, "scripts"), join(root, "scripts"))
  writeFileSync(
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
    "utf8",
  )
  return root
}

const SNAPSHOT = stageBoundSnapshot()
process.on("exit", () => rmSync(SNAPSHOT, { recursive: true, force: true }))
after(() => rmSync(SNAPSHOT, { recursive: true, force: true }))

const { Effect } = await import("effect")
const { Tool } = await import("@opencode/plugin/effect")
const mod = await import(join(SNAPSHOT, "plugins", "relay-leg-guard.ts"))
const Plugin = mod.default
const {
  commandRefusal,
  effectRelayLegGuard,
  gatherSessionChain,
  killArguments,
  readProcSession,
  relayScope,
  resolvePath,
  roomRoots,
  roomRootsCommand,
  serviceRefusal,
} = mod

const runEff = (eff) => Effect.runPromise(eff)

function makeCtx(sessions, directory = "/work/tree") {
  const reads = []
  const hooks = {}
  const forbiddenRegistrations = []
  return {
    reads,
    hooks,
    forbiddenRegistrations,
    ctx: {
      location: { directory },
      session: {
        get: ({ sessionID }) => {
          reads.push(sessionID)
          const value = sessions[sessionID]
          if (value instanceof Error) return Effect.fail(value)
          return Effect.succeed(value)
        },
      },
      tool: {
        hook: (name, callback) => {
          hooks[name] = callback
          return Effect.succeed({ dispose: Effect.void })
        },
      },
      permission: {
        hook: (name) => {
          forbiddenRegistrations.push(`permission.${name}`)
          return Effect.fail(new Error("permission.hook must never be registered"))
        },
      },
      event: {
        subscribe: () => {
          forbiddenRegistrations.push("event.subscribe")
          throw new Error("event.subscribe must never be called")
        },
      },
    },
  }
}

function makeRoomRunner(handler) {
  const calls = []
  const run = (command, args) => {
    calls.push({ command, args })
    return Effect.gen(function* () {
      const value = typeof handler === "function" ? handler(command, args) : handler
      if (value instanceof Error) return yield* Effect.fail(value)
      return value
    })
  }
  return { calls, run }
}

function fakeProc(entries, myUid = 1000) {
  return {
    getuid: () => myUid,
    lstat: (path) => {
      const id = Number(path.split("/")[2])
      const entry = entries[id]
      if (!entry) {
        const err = new Error(`ENOENT: ${path}`)
        err.code = "ENOENT"
        throw err
      }
      if (entry.lstatError) throw entry.lstatError
      return { uid: entry.uid ?? myUid }
    },
    readFile: (path) => {
      const parts = path.split("/")
      const id = Number(parts[2])
      const leaf = parts[3]
      const entry = entries[id]
      if (!entry) {
        const err = new Error(`ENOENT: ${path}`)
        err.code = "ENOENT"
        throw err
      }
      if (leaf === "stat") {
        if (entry.statError) throw entry.statError
        if (entry.stat === undefined) {
          const err = new Error(`ENOENT: ${path}`)
          err.code = "ENOENT"
          throw err
        }
        return entry.stat
      }
      if (leaf === "environ") {
        if (entry.environError) throw entry.environError
        if (entry.environ === undefined) {
          const err = new Error(`ENOENT: ${path}`)
          err.code = "ENOENT"
          throw err
        }
        return Buffer.from(entry.environ, "utf8")
      }
      throw new Error(`unexpected proc path: ${path}`)
    },
  }
}

async function runBefore(hooks, sessionID, command, id = "call_1", extra = {}) {
  const event = { tool: "shell", sessionID, id, messageID: "msg_1", input: { command, ...extra } }
  const snapshot = structuredClone(event)
  try {
    await runEff(hooks["execute.before"](event))
    assert.deepEqual(event, snapshot, "guard never mutates shell tool arguments")
    return { allowed: true }
  } catch (err) {
    assert.ok(err instanceof Tool.Error, `expected Tool.Error, got ${err}`)
    return { allowed: false, message: err.message, error: err }
  }
}

const ROOTS = { worktree: "/work/tree", scratch: "/scratch/program" }
const NO_SCRATCH = { worktree: "/work/tree", scratch: null }

test("Effect-native plugin export registers only execute.before with zero permission/after/event hooks", async () => {
  assert.equal(Plugin.id, "opencode-companion.relay-leg-guard")
  assert.equal(Plugin.effect, effectRelayLegGuard)
  assert.equal(Plugin.setup, undefined)
  assert.equal(mod.ShellOwners, undefined)
  assert.equal(mod.ROOTS_DEADLINE_MS, undefined)

  const f = makeCtx({})
  await runEff(Plugin.effect(f.ctx))
  assert.deepEqual(Object.keys(f.hooks), ["execute.before"])
  assert.deepEqual(f.forbiddenRegistrations, [])
})

test("parentID chain gathered nearest-first via ctx.session.get makes ONE oc.sh room relay roots --chain call", async () => {
  const f = makeCtx({
    ses_child: { id: "ses_child", parentID: "ses_helper" },
    ses_helper: { id: "ses_helper", parentID: "ses_leg" },
    ses_leg: { id: "ses_leg" },
  })
  const runner = makeRoomRunner({
    ok: true,
    data: { found: true, leg: "ses_leg", socket: "[ap:LEG1]", roots_found: true, worktree: "/work/tree", scratch: "/scratch/program" },
  })
  const chain = await runEff(gatherSessionChain(f.ctx, "ses_child"))
  assert.deepEqual(chain, ["ses_child", "ses_helper", "ses_leg"])
  assert.deepEqual(roomRootsCommand(chain), ["room", "relay", "roots", "--chain", "ses_child,ses_helper,ses_leg", "--json"])

  const scope = await runEff(relayScope(f.ctx, "ses_child", { ocSh: "/repo/scripts/oc.sh", run: runner.run }))
  assert.equal(scope.status, "inside")
  assert.equal(scope.legID, "ses_leg")
  assert.equal(scope.socket, "[ap:LEG1]")
  assert.deepEqual(scope.chain, ["ses_child", "ses_helper", "ses_leg"])
  assert.deepEqual(scope.roots, ROOTS)
  assert.deepEqual(runner.calls, [
    { command: "bash", args: ["/repo/scripts/oc.sh", "room", "relay", "roots", "--chain", "ses_child,ses_helper,ses_leg", "--json"] },
  ])
})

test("no_row (found: false) is outside coverage even if legacy session.metadata claims relay-leg; role is sole truth", async () => {
  const f = makeCtx({
    ses_fake: { id: "ses_fake", metadata: { launcher: "oc_relay", row: "IMPL.primary", kind: "seat" } },
  })
  const runner = makeRoomRunner({ ok: true, data: { found: false } })
  await runEff(Plugin.effect(f.ctx, { ocSh: "/repo/scripts/oc.sh", run: runner.run }))

  const res = await runBefore(f.hooks, "ses_fake", "opencode service restart")
  assert.equal(res.allowed, true)
  assert.equal(runner.calls.length, 1)
})

test("unknown_coverage, not_known, non-zero exit, malformed JSON, session.get error and cycle fail closed with Tool.Error", async () => {
  const badRoomAnswers = [
    { ok: false, code: "unknown_coverage", message: "engine store unavailable" },
    { ok: false, error: { code: "not_known", message: "coverage unknown" } },
    { ok: true, data: { found: "yes" } },
    { ok: true, data: { found: true, leg: "", roots_found: false } },
    new Error("bash failed: exited 5"),
  ]
  for (const answer of badRoomAnswers) {
    const f = makeCtx({ ses_1: { id: "ses_1" } })
    const runner = makeRoomRunner(answer)
    await runEff(Plugin.effect(f.ctx, { ocSh: "/repo/scripts/oc.sh", run: runner.run }))
    const res = await runBefore(f.hooks, "ses_1", "ls -la")
    assert.equal(res.allowed, false, JSON.stringify(answer))
    assert.match(res.message, /cannot verify relay scope/)
  }

  for (const sessions of [
    { ses_1: new Error("session DB unavailable") },
    { ses_1: { id: "wrong_id" } },
    { ses_1: { id: "ses_1", parentID: "ses_2" }, ses_2: { id: "ses_2", parentID: "ses_1" } },
  ]) {
    const f = makeCtx(sessions)
    const runner = makeRoomRunner({ ok: true, data: { found: false } })
    await runEff(Plugin.effect(f.ctx, { ocSh: "/repo/scripts/oc.sh", run: runner.run }))
    const res = await runBefore(f.hooks, "ses_1", "ls -la")
    assert.equal(res.allowed, false)
    assert.match(res.message, /cannot verify relay scope/)
    assert.equal(runner.calls.length, 0)
  }
})

test("direct and nested execute.before calls reject on their own call id with zero cross-hook map", async () => {
  const f = makeCtx({ ses_leg: { id: "ses_leg" } })
  const runner = makeRoomRunner({
    ok: true,
    data: { found: true, leg: "ses_leg", socket: "[ap:LEG]", roots_found: true, worktree: "/work/tree", scratch: null },
  })
  await runEff(Plugin.effect(f.ctx, { ocSh: "/repo/scripts/oc.sh", run: runner.run }))

  const direct = await runBefore(f.hooks, "ses_leg", "opencode service restart", "call_outer")
  assert.equal(direct.allowed, false)
  assert.match(direct.message, /service lifecycle command refused/)

  // Nested tool.call runs execute.before on a distinct nested id without touching permission.evaluate.
  const nested = await runBefore(f.hooks, "ses_leg", "rm -rf /outside", "call_nested_42")
  assert.equal(nested.allowed, false)
  assert.match(nested.message, /recursive rm outside the worktree and scratch roots refused/)

  // Unrelated tools never read session or Room.
  const readsBefore = f.reads.length
  const callsBefore = runner.calls.length
  await runEff(f.hooks["execute.before"]({ tool: "read", sessionID: "ses_leg", id: "call_read", input: { filePath: "/work/a" } }))
  assert.equal(f.reads.length, readsBefore)
  assert.equal(runner.calls.length, callsBefore)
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
  "kill -0 42", "kill -l", "kill -L", "kill --list", "kill --table", "kill --signal 0 42",
  "sudo pwd", "npm install example", "curl https://example.invalid",
  "echo 'opencode service restart'", "printf '%s' restart_oc_server.sh",
  "python3 - <<'PY'\nprint('opencode service restart')\nPY",
  "opencode service \"$ACTION\"", "systemctl '$ACTION' example", "echo 'unterminated",
]

test("service lifecycle and restart-script predicates refuse named commands and allow read-only/unparsable", () => {
  for (const command of SERVICES) {
    const refusal = serviceRefusal(command)
    assert.match(refusal ?? "", /^relay leg guard \(C2\): /, command)
    assert.equal(refusal.split("\n").length, 1)
  }
  for (const command of READ_ONLY) assert.equal(serviceRefusal(command), null, command)
})

test("root and git predicates enforce worktree/scratch boundaries, nullable scratch, and unverified roots", async () => {
  const allowAllKills = () => Effect.succeed({ status: "own" })
  const cases = [
    ["rm -rf ./temporary", false], ["rm -r -f /scratch/program/cache", false], ["rm --recursive --force /outside", true],
    ["rm -rf ../../outside", true], ["rm -rf /work/tree-other", true], ["rm -r /outside", true], ["rm -R /outside", true],
    ["rm -r ./temporary", false], ["rm -f /outside", false],
    ["git reset --hard HEAD", true], ["git reset --soft HEAD", false], ["git push --force origin topic", true],
    ["git push --force-with-lease origin topic", true], ["git push origin +HEAD:topic", true], ["git push origin topic", false],
    ["git -C /outside branch -D old", true], ["git -C/work/tree branch -D old", false], ["git branch -D old", false],
    ["git --work-tree /outside branch -d old", true], ["git -C /outside push origin --delete old", true],
    ["git push origin --delete old", false], ["cd /outside; rm -rf relative", true],
    ["bash -c 'rm -rf /outside'", true], ["(cd /outside; pwd); rm -rf temporary", false],
    ["false && cd /outside; rm -rf temporary", false], ["rm -rf \"$TARGET\"", false],
    ["rm -rf /work/*", false], ["rm -rf '/outside/*'", true],
    ["echo 'rm -rf /outside'", false], ["rm -rf 'unfinished", false],
  ]
  for (const [command, denied] of cases) {
    const res = await runEff(commandRefusal({ command }, "/work/tree", { roots: ROOTS, checkKill: allowAllKills }))
    assert.equal(Boolean(res), denied, command)
  }

  // Nullable scratch keeps worktree deletable and refuses scratch.
  assert.equal(Boolean(await runEff(commandRefusal({ command: "rm -rf /scratch/program/cache" }, "/work/tree", { roots: NO_SCRATCH, checkKill: allowAllKills }))), true)
  assert.equal(Boolean(await runEff(commandRefusal({ command: "rm -rf /work/tree/build" }, "/work/tree", { roots: NO_SCRATCH, checkKill: allowAllKills }))), false)

  // Unverified roots (roots_found: false) refuse ONLY the two root-scoped rules with locked messages.
  assert.equal(
    await runEff(commandRefusal({ command: "rm -rf ./anything" }, "/work/tree", { roots: null, checkKill: allowAllKills })),
    "relay leg guard (C2): cannot verify worktree/scratch roots from Room; recursive rm refused",
  )
  assert.equal(
    await runEff(commandRefusal({ command: "git branch -D topic" }, "/work/tree", { roots: null, checkKill: allowAllKills })),
    "relay leg guard (C2): cannot verify worktree root from Room; branch deletion refused",
  )
  assert.equal(
    await runEff(commandRefusal({ command: "git push origin --delete topic" }, "/work/tree", { roots: null, checkKill: allowAllKills })),
    "relay leg guard (C2): cannot verify worktree root from Room; branch deletion refused",
  )
  assert.equal(await runEff(commandRefusal({ command: "ls -la" }, "/work/tree", { roots: null, checkKill: allowAllKills })), null)
  assert.equal(Boolean(await runEff(commandRefusal({ command: "git reset --hard" }, "/work/tree", { roots: null, checkKill: allowAllKills }))), true)

  // Windows paths & relative scratch resolution via roomRoots.
  assert.deepEqual(
    roomRoots({ ok: true, data: { found: true, roots_found: true, worktree: "E:\\work\\tree", scratch: "rel-scratch" } }),
    { worktree: "/mnt/e/work/tree", scratch: "/mnt/e/work/tree/rel-scratch" },
  )
  assert.equal(roomRoots({ ok: true, data: { found: true, roots_found: false, worktree: null, scratch: null } }), null)
})

test("path resolution handles Windows paths, symlinks before .. and symlink loops", (t) => {
  const root = mkdtempSync(join(tmpdir(), "relay-leg-guard-paths-"))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  for (const folder of ["work", "external/nested", "scratch"]) mkdirSync(join(root, folder), { recursive: true })
  symlinkSync(join(root, "external/nested"), join(root, "work/link"))
  symlinkSync("loop", join(root, "work/loop"))
  assert.equal(resolvePath("E:\\folder\\..\\target", null), "/mnt/e/target")
  assert.equal(resolvePath("link/../victim", join(root, "work")), join(root, "external/victim"))
  assert.equal(resolvePath("loop/file", join(root, "work")), null)
})

test("killArguments parses POSIX signals, PIDs, -pgid, 0, -1, and read-only forms", () => {
  const words = (cmd) => cmd.split(" ").map((value) => ({ value, dynamic: value.includes("$"), quoted: false, glob: false }))
  assert.deepEqual(killArguments(words("1234")), { targets: [{ kind: "pid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-TERM 1234")), { targets: [{ kind: "pid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-9 1234")), { targets: [{ kind: "pid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-- 1234")), { targets: [{ kind: "pid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-TERM -1234")), { targets: [{ kind: "pgid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-9 -1234")), { targets: [{ kind: "pgid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-- -1234")), { targets: [{ kind: "pgid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-s TERM -1234")), { targets: [{ kind: "pgid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-n 9 -1234")), { targets: [{ kind: "pgid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-9 -- -1234")), { targets: [{ kind: "pgid", id: 1234 }], readOnly: false })
  assert.deepEqual(killArguments(words("-9 -1")), { targets: [{ kind: "broadcast" }], readOnly: false })
  assert.deepEqual(killArguments(words("-- -1")), { targets: [{ kind: "broadcast" }], readOnly: false })
  assert.deepEqual(killArguments(words("-TERM 0")), { targets: [{ kind: "self_group" }], readOnly: false })
  assert.equal(killArguments(words("-0 1234")).readOnly, true)
  assert.equal(killArguments(words("-l 15")).readOnly, true)
  assert.equal(killArguments(words("-L")).readOnly, true)
  assert.equal(killArguments(words("--list")).readOnly, true)
  assert.equal(killArguments(words("--table")).readOnly, true)
  assert.equal(killArguments(words("--signal=0 -1234")).readOnly, true)
})

test("U3H-T1 direct O(1) /proc/<id> kill ownership allows own PID & -pgid and fails closed on every other case", async () => {
  const sessions = {
    ses_conductor: { id: "ses_conductor" },
    ses_leg: { id: "ses_leg", parentID: "ses_conductor" },
    ses_helper: { id: "ses_helper", parentID: "ses_leg" },
    ses_sibling: { id: "ses_sibling", parentID: "ses_leg" },
    ses_attempt: { id: "ses_attempt" },
    ses_other_leg: { id: "ses_other_leg" },
    ses_unrowed: { id: "ses_unrowed" },
    ses_unknown: new Error("session unavailable"),
  }
  const f = makeCtx(sessions)
  const roomByFirst = {
    ses_helper: { ok: true, data: { found: true, leg: "ses_leg", socket: "[ap:LEG]", roots_found: true, worktree: "/work/tree", scratch: null } },
    ses_leg: { ok: true, data: { found: true, leg: "ses_leg", socket: "[ap:LEG]", roots_found: true, worktree: "/work/tree", scratch: null } },
    ses_sibling: { ok: true, data: { found: true, leg: "ses_leg", socket: "[ap:LEG]", roots_found: true, worktree: "/work/tree", scratch: null } },
    ses_attempt: { ok: true, data: { found: true, leg: "ses_attempt", socket: "[ap:LEG]", roots_found: true, worktree: "/work/tree", scratch: null } },
    ses_other_leg: { ok: true, data: { found: true, leg: "ses_other_leg", socket: "[ap:OTHER]", roots_found: true, worktree: "/work/other", scratch: null } },
    ses_conductor: { ok: true, data: { found: false } },
    ses_unrowed: { ok: true, data: { found: false } },
  }
  const runner = makeRoomRunner((_cmd, args) => {
    const chainArg = args[args.indexOf("--chain") + 1]
    const first = chainArg.split(",")[0]
    return roomByFirst[first] ?? { ok: false, code: "unknown_coverage", message: "unexpected" }
  })

  const eacces = Object.assign(new Error("EACCES"), { code: "EACCES" })
  const proc = fakeProc({
    // Own PIDs and PGIDs (note parentheses in comm for 202!)
    101: { uid: 1000, environ: "HOME=/home/u\0OPENCODE_SESSION_ID=ses_helper\0" },
    102: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_leg\0" },
    103: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_sibling\0" },
    104: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_attempt\0" },
    202: { uid: 1000, stat: "202 (bash (sub)) S 100 202 100 0 -1", environ: "OPENCODE_SESSION_ID=ses_sibling\0" },
    // Disallowed owners & error cases
    301: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_other_leg\0" },
    302: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_unrowed\0" },
    303: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_conductor\0" }, // ancestor outside leg!
    304: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_unknown\0" },
    305: { uid: 2000, environ: "OPENCODE_SESSION_ID=ses_helper\0" }, // UID mismatch
    306: { uid: 1000, stat: "306 (worker) S 100 999 100 0 -1", environ: "OPENCODE_SESSION_ID=ses_helper\0" }, // pgrp !== pgid
    307: { uid: 1000, environ: "PATH=/usr/bin\0" }, // missing OPENCODE_SESSION_ID
    308: { uid: 1000, environ: "OPENCODE_SESSION_ID=ses_helper\0OPENCODE_SESSION_ID=ses_leg\0" }, // duplicate
    309: { uid: 1000, environ: "OPENCODE_SESSION_ID=not_valid\0" }, // invalid session id
    310: { uid: 1000, environError: eacces }, // unreadable /proc/<id>/environ
    311: { uid: 1000, statError: eacces, environ: "OPENCODE_SESSION_ID=ses_helper\0" }, // unreadable /proc/<id>/stat
  })

  await runEff(Plugin.effect(f.ctx, { ocSh: "/repo/scripts/oc.sh", run: runner.run, proc }))

  // Allowed: read-only, target 0, own PIDs, own PGID (even with parens in comm), dynamic lexical-limit targets.
  for (const cmd of [
    "kill -0 301", "kill -l", "kill -L", "kill --list", "kill --table", "kill --signal=0 -1",
    "kill 0", "kill -TERM 0", "kill -9 0", "kill -- 0",
    "kill 101", "kill -TERM 102", "kill -9 103", "kill -- 104",
    "kill -TERM -202", "kill -9 -202", "kill -- -202", "kill -s TERM -202", "kill -9 -- -202",
    "kill $PID", "kill -$PGID", "kill $(echo 1)",
  ]) {
    const res = await runBefore(f.hooks, "ses_helper", cmd)
    assert.equal(res.allowed, true, `expected allow for: ${cmd} (got ${res.message})`)
  }

  // Refused: broadcast -1, other leg, no_row, ancestor conductor outside leg, unknown, UID mismatch,
  // leaderless/ENOENT PGID, pgrp !== pgid, missing/duplicate/invalid env, unreadable /proc.
  for (const cmd of [
    "kill -9 -1", "kill -TERM -1", "kill -- -1", "kill -s KILL -1", "kill -1",
    "kill 301", "kill -9 302", "kill 303", "kill 304", "kill 305",
    "kill -9 -306", "kill 307", "kill 308", "kill 309", "kill 310",
    "kill -TERM -311", "kill 99999", "kill -TERM -99999",
  ]) {
    const res = await runBefore(f.hooks, "ses_helper", cmd)
    assert.equal(res.allowed, false, `expected Tool.Error refusal for: ${cmd}`)
    assert.match(res.message, /^relay leg guard \(C2\): /)
  }

  // Direct readProcSession sanity check on malformed stat.
  const badStat = readProcSession({ kind: "pgid", id: 400 }, fakeProc({ 400: { uid: 1000, stat: "400 no-paren", environ: "OPENCODE_SESSION_ID=ses_helper\0" } }))
  assert.equal(badStat.ok, false)
})
