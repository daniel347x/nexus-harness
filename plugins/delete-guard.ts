/** The delete guard on OpenCode's shell tool (docs/delete-guard.md): the same check, switch and reviewer as the
 * Claude host's hook. A command holding a delete token, while the switch is not off, goes to the Python check
 * (`scripts/oc_delete_guard.py bridge`); its refusal is answered through the permission hook, so nothing in the
 * command runs. Every other call is untouched: one regular expression, no process, no file read. */
import { spawn } from "node:child_process"
import { readFile } from "node:fs/promises"
import { homedir } from "node:os"
import { join, posix } from "node:path"
import { sourceRoot } from "./source-context.ts"

const BRIDGE_DEADLINE_MS = 15_000
/** scripts/claude_headless/delete_guard.py's PREFILTER, character for character (test_delete_guard.mjs checks). */
export const PREFILTER = /\brm\b|rmdir|-delete|rmtree|rimraf|\bclean\b|worktree\s+remove|--delete|Remove-Item|\brd\s|rmSync|fs\.rm/i
const MODES = new Set(["off", "shadow", "enforce"])
export const BRIDGE_FAILED = "Refused by the delete guard: this command holds a delete, and the guard's check could not " +
  "run (its bridge failed), so it is refused rather than allowed unread. Nothing in this command ran. Delete only " +
  "inside your own scratch or worktree, or report it to whoever started you."

const record = (value: unknown): value is Record<string, any> => value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => record(value) && "data" in value ? value.data : value

export function statePath(): string {
  return process.env.DELETE_GUARD_STATE_DIR || join(homedir(), ".local/state/opencode-companion/delete-guard")
}

/** The live switch (state mode.json), else the repository default (config/delete-guard.json), else off: read on
 * every call that holds a delete token, so a mode change needs no restart. */
// @beacon[
//   id=delete-guard@readMode,
//   slice_labels=opc-claude-seats,opc-runtime-code,opc-delete-guard,
//   kind=ast,
//   comment=Reads the live external delete-guard switch (state mode.json) falling back to startup-pinned sourceRoot()/config/delete-guard.json on every OpenCode shell call matching PREFILTER (stays pinned because live mode is external and to avoid duplicating published_source in TypeScript).,
// ]
export async function readMode(paths = [join(statePath(), "mode.json"), join(sourceRoot(), "config/delete-guard.json")]): Promise<string> {
  for (const path of paths) {
    try {
      const value = JSON.parse(await readFile(path, "utf8"))
      if (record(value) && MODES.has(value.mode)) return value.mode
    } catch { /* unreadable or malformed: the next source */ }
  }
  return "off"
}

/** The folder OpenCode starts a shell call in: its workdir (relative to the session folder; `~` is the home
 * folder), else the session folder. */
export function startFolder(workdir: unknown, base: unknown): string | null {
  const folder = (value: unknown, from: string | null): string | null => {
    if (typeof value !== "string" || !value) return null
    if (/^[A-Za-z]:[\\/]/.test(value)) return value
    if (value === "~" || value.startsWith("~/")) return posix.normalize(homedir() + value.slice(1))
    if (value.startsWith("/")) return posix.normalize(value)
    return from ? posix.normalize(posix.join(from, value)) : null
  }
  const root = folder(base, null)
  return workdir === undefined || workdir === null || workdir === "" ? root : folder(workdir, root)
}

export function processJSON(command: string, args: string[], input: any, timeout: number): Promise<any> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { stdio: ["pipe", "pipe", "pipe"] })
    let output = "", error = ""
    const timer = setTimeout(() => { child.kill(); reject(new Error("the delete guard's bridge exceeded its deadline")) }, timeout)
    child.stdout.setEncoding("utf8").on("data", (text) => { output += text })
    child.stderr.setEncoding("utf8").on("data", (text) => { error += text })
    child.on("error", (failure) => { clearTimeout(timer); reject(failure) })
    child.stdin.on("error", () => {})
    child.on("close", (code) => {
      clearTimeout(timer)
      if (code !== 0) { reject(new Error(error || `the delete guard's bridge exited ${code}`)); return }
      try { resolve(JSON.parse(output)) } catch (failure) { reject(failure) }
    })
    child.stdin.end(JSON.stringify(input))
  })
}

export async function bridge(request: any): Promise<any> {
  return processJSON("python3", [join(sourceRoot(), "scripts/oc_delete_guard.py"), "bridge"], request, BRIDGE_DEADLINE_MS)
}

// @beacon[
//   id=delete-guard@setupDeleteGuard,
//   slice_labels=opc-claude-seats,opc-delete-guard,
//   kind=ast,
//   comment=The OpenCode side of the delete guard: on every shell call, a command with a delete token while the switch is not off goes through the shared Python check (bridge) with its start folder and session context; a refusal is answered deny by the permission hook with the guard's message. A failed bridge refuses in enforce (never allows a delete unread) and passes in shadow; a guard failure never breaks a step.,
// ]
export async function setupDeleteGuard(ctx: any, options: any = {}): Promise<() => void> {
  const refused = new Map<string, string>()
  const check = options.bridge ?? bridge
  const mode = options.mode ?? readMode
  const key = (session: unknown, call: unknown) => typeof session === "string" && typeof call === "string"
    ? JSON.stringify([session, call]) : null
  await ctx.tool.hook("execute.before", async (event: any) => {
    try {
      if (event?.tool !== "shell") return
      const id = key(event.sessionID, event.id)
      if (id === null) return
      refused.delete(id)
      const input = record(event.input) ? event.input : {}
      const command = input.command ?? input.cmd
      if (typeof command !== "string" || !PREFILTER.test(command)) return
      const current = await mode()
      if (current === "off") return
      let session: any = {}
      try { session = unwrap(await ctx.session.get({ sessionID: event.sessionID })) ?? {} } catch {}
      const metadata = record(session?.metadata) ? session.metadata : {}
      const cwd = startFolder(input.workdir ?? input.cwd, session?.directory ?? ctx.location?.directory)
      const context: Record<string, unknown> = { title: session?.title }
      for (const name of ["launcher", "row", "kind", "parent_seat", "role", "program", "socket", "agent"]) {
        if (metadata[name] !== undefined) context[name] = metadata[name]
      }
      let answer: any
      try {
        answer = await check({ command, cwd, session: event.sessionID, backend: "opencode", context })
      } catch {
        answer = current === "enforce" ? { deny: true, message: BRIDGE_FAILED } : null
      }
      if (answer?.deny === true && typeof answer.message === "string") refused.set(id, answer.message)
    } catch { /* A guard failure never breaks a step. */ }
  })
  await ctx.permission.hook("evaluate", (event: any) => {
    try {
      if (event?.source?.type !== "tool") return
      const id = key(event.sessionID, event.source.id)
      if (id === null) return
      const message = refused.get(id)
      if (message === undefined) return
      event.effect = "deny"
      event.message = message
    } catch { /* Leave the original permission evaluation alone. */ }
  })
  await ctx.tool.hook("execute.after", (event: any) => {
    const id = key(event?.sessionID, event?.id)
    if (id !== null) refused.delete(id)
  })
  return () => { refused.clear() }
}

const DeleteGuardPlugin = { id: "opencode-companion.delete-guard", setup: setupDeleteGuard }
export default DeleteGuardPlugin
