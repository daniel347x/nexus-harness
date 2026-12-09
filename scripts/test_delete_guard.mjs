// The delete guard's OpenCode plugin (docs/delete-guard.md): its prefilter is the Python one, the shared vectors
// pass through its bridge, and its hooks deny exactly what the bridge refuses. Command texts are judged, never run;
// the hook tests use a fake bridge, so no reviewer starts.
import assert from "node:assert/strict"
import test from "node:test"
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import Plugin, { BRIDGE_FAILED, PREFILTER, processJSON, readMode, setupDeleteGuard, startFolder } from "../plugins/delete-guard.ts"

const SCRIPTS = dirname(fileURLToPath(import.meta.url))
const VECTORS = JSON.parse(readFileSync(join(SCRIPTS, "fixtures/delete_guard_vectors.json"), "utf8"))
const ENV = VECTORS.environment
const expand = (value) => Array.isArray(value)
  ? value.map(expand)
  : typeof value === "string" ? value.replaceAll("@REPOS@", ENV.repos_root).replaceAll("@HOME@", ENV.home) : value

test("one plain optional plugin export with the promise-API setup entry point", () => {
  assert.equal(Plugin.id, "opencode-companion.delete-guard")
  assert.equal(Plugin.setup, setupDeleteGuard)
})

test("the prefilter is the Python check's, character for character", () => {
  const python = readFileSync(join(SCRIPTS, "claude_headless/delete_guard.py"), "utf8")
  const call = python.slice(python.indexOf("PREFILTER = re.compile("), python.indexOf(", re.I)", python.indexOf("PREFILTER = re.compile(")))
  const source = [...call.matchAll(/r'([^']*)'/g)].map((m) => m[1]).join("")
  assert.equal(PREFILTER.source, source)
  assert.equal(PREFILTER.flags, "i")
})

test("every vector the guard refuses holds a delete token the plugin sees", () => {
  for (const vector of VECTORS.vectors) {
    if (vector.expect === "refuse") assert.ok(PREFILTER.test(expand(vector.command)), vector.id)
  }
})

test("the shared vectors through the plugin's bridge (the Python check, judge only)", async () => {
  const script = join(SCRIPTS, "oc_delete_guard.py")
  for (const vector of VECTORS.vectors) {
    const answer = await processJSON("python3", [script, "bridge"], {
      command: expand(vector.command), cwd: expand(vector.cwd), judge_only: true,
      ...(vector.approved ? { approved: expand(vector.approved) } : {}),
      environment: { home: ENV.home, repos: ENV.repos_root } }, 30_000)
    assert.equal(answer.refuse ? "refuse" : "allow", vector.expect, `${vector.id}: ${vector.why}`)
  }
})

test("the switch: the live mode.json, else the shipped enforce default, else off", async (t) => {
  const dir = mkdtempSync(join(tmpdir(), "delete-guard-mode-"))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const live = join(dir, "mode.json"), config = join(SCRIPTS, "../config/delete-guard.json")
  assert.equal(await readMode([live, config]), "enforce")
  writeFileSync(live, JSON.stringify({ mode: "off" }))
  assert.equal(await readMode([live, config]), "off")
  writeFileSync(live, "{broken")
  assert.equal(await readMode([live, config]), "enforce")
  assert.equal(await readMode([join(dir, "none.json")]), "off")
})

test("the start folder: workdir relative to the session folder, ~ the home folder", () => {
  assert.equal(startFolder(undefined, "/work/tree"), "/work/tree")
  assert.equal(startFolder("sub/../x", "/work/tree"), "/work/tree/x")
  assert.equal(startFolder("/abs", "/work/tree"), "/abs")
  assert.ok(startFolder("~/a", "/work").endsWith("/a"))
  assert.equal(startFolder("rel", undefined), null)
})

function context(session = { id: "ses_x", title: "[ap:PROG]-001 ▸ helper", directory: "/work/tree", metadata: { kind: "helper" } }) {
  const hooks = {}
  return { hooks, ctx: {
    location: { directory: "/elsewhere" },
    session: { get: async () => ({ data: session }) },
    tool: { hook: async (name, callback) => { hooks[name] = callback } },
    permission: { hook: async (name, callback) => { hooks["permission." + name] = callback } },
  } }
}

async function run(hooks, command, extra = {}) {
  await hooks["execute.before"]({ tool: "shell", id: "call", sessionID: "ses_x", input: { command, ...extra } })
  const event = { source: { type: "tool", id: "call" }, sessionID: "ses_x" }
  hooks["permission.evaluate"](event)
  return event
}

test("enforce: a refused delete is denied with the bridge's message; the request carries folder and session", async () => {
  const f = context(), requests = []
  await setupDeleteGuard(f.ctx, { mode: async () => "enforce",
    bridge: async (request) => { requests.push(request); return { deny: true, message: "Refused by the delete guard: x" } } })
  const event = await run(f.hooks, 'rm -rf "$HOME"', { workdir: "sub" })
  assert.equal(event.effect, "deny")
  assert.equal(event.message, "Refused by the delete guard: x")
  assert.deepEqual(requests[0], { command: 'rm -rf "$HOME"', cwd: "/work/tree/sub", session: "ses_x", backend: "opencode",
    context: { title: "[ap:PROG]-001 ▸ helper", kind: "helper" } })
  await f.hooks["execute.after"]({ sessionID: "ses_x", id: "call" })
  const later = { source: { type: "tool", id: "call" }, sessionID: "ses_x" }
  f.hooks["permission.evaluate"](later)
  assert.equal(later.effect, undefined)
})

test("no delete token, mode off, another tool or an allowed answer: no bridge call or no denial", async () => {
  const f = context(), requests = []
  let current = "enforce"
  await setupDeleteGuard(f.ctx, { mode: async () => current,
    bridge: async (request) => { requests.push(request); return { deny: false, message: null } } })
  assert.equal((await run(f.hooks, "git status && ls")).effect, undefined)
  assert.equal(requests.length, 0)
  assert.equal((await run(f.hooks, "rm -rf /tmp/x")).effect, undefined)
  assert.equal(requests.length, 1)
  current = "off"
  assert.equal((await run(f.hooks, 'rm -rf "$HOME"')).effect, undefined)
  assert.equal(requests.length, 1)
  await f.hooks["execute.before"]({ tool: "read", id: "call", sessionID: "ses_x", input: { command: "rm -rf /" } })
  assert.equal(requests.length, 1)
})

test("a failed bridge refuses in enforce and passes in shadow", async () => {
  for (const [mode, effect] of [["enforce", "deny"], ["shadow", undefined]]) {
    const f = context()
    await setupDeleteGuard(f.ctx, { mode: async () => mode, bridge: async () => { throw new Error("python3 missing") } })
    const event = await run(f.hooks, 'rm -rf "$HOME"')
    assert.equal(event.effect, effect, mode)
    if (effect) assert.equal(event.message, BRIDGE_FAILED)
  }
})
