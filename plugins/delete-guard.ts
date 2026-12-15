/**
 * Effect-native delete guard on OpenCode's shell tool.
 *
 * A shell command holding a delete token (`PREFILTER`), while the static switch in
 * `config/delete-guard.json` is not `off`, gathers the session's own `parentID` chain nearest-first
 * via `ctx.session.get` (cycle-checked, zero launch-metadata reads) and runs
 * `scripts/oc_delete_guard.py bridge` through `plugins/index.ts`'s Effect-native `runScopedJSON`
 * (zero local subprocess deadlines; fiber interruption kills `-pgid` and reaps uninterruptibly).
 *
 * Rejections fail directly in `execute.before` via `Tool.Error` on the call's own id (direct and
 * nested `tool.call` invocations alike) in `enforce` mode — including on unreadable config,
 * session-read failure, bridge failure, or malformed bridge response — while logging visibly in
 * `shadow` and every mode without ever refusing in `shadow` or `off`.
 */
import { readFileSync } from "node:fs"
import { homedir } from "node:os"
import { join, posix } from "node:path"
import { Effect } from "effect"
import { Tool } from "@opencode/plugin/effect"
import { sourceRoot } from "./source-context.ts"

/** scripts/claude_headless/delete_guard.py's PREFILTER, character for character (test_delete_guard.mjs checks). */
export const PREFILTER = /\brm\b|rmdir|-delete|rmtree|rimraf|\bclean\b|worktree\s+remove|--delete|Remove-Item|\brd\s|rmSync|fs\.rm/i

const MODES = new Set(["off", "shadow", "enforce"])

export const BRIDGE_FAILED =
  "Refused by the delete guard: this command holds a delete, and the guard's check could not " +
  "run (its bridge failed), so it is refused rather than allowed unread. Nothing in this command ran. Delete only " +
  "inside your own scratch or worktree, or ask Desk via `oc.sh ask \"role:desk\"`."

const record = (value: unknown): value is Record<string, any> =>
  value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => (record(value) && "data" in value ? value.data : value)
const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error))

// @beacon[
//   id=delete-guard@readMode,
//   slice_labels=opc-claude-seats,opc-runtime-code,opc-delete-guard,opc-opencode-sessions,
//   kind=ast,
//   comment=Single isolated delete-guard mode reader (swappable to Room N-3 delete_guard_mode once built): reads mode solely from admitted sourceRoot()/config/delete-guard.json and throws visibly on any missing, unreadable, malformed, or invalid config (fail closed; zero sidecar override or silent fallback).,
// ]
export function readMode(configPath: string = join(sourceRoot(), "config", "delete-guard.json")): string {
  let raw: string
  try {
    raw = readFileSync(configPath, "utf8")
  } catch (error: any) {
    throw new Error(`cannot read ${configPath}: ${error?.code || errorText(error)}`)
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch (error: any) {
    throw new Error(`${configPath}: not valid JSON (${errorText(error)})`)
  }
  if (!record(parsed) || typeof parsed.mode !== "string" || !MODES.has(parsed.mode)) {
    throw new Error(`${configPath}: mode must be one of off|shadow|enforce`)
  }
  return parsed.mode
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

function invokeScopedJSON(command: string, args: readonly string[], stdinPayload?: unknown): Effect.Effect<any, Error> {
  return Effect.gen(function* () {
    const mod = yield* Effect.tryPromise({
      try: () => import("./index.ts"),
      catch: (err) => (err instanceof Error ? err : new Error(String(err))),
    })
    return yield* mod.runScopedJSON(command, args, stdinPayload)
  })
}

function asEffect<T>(valueOrThunk: () => any): Effect.Effect<T, Error> {
  return Effect.gen(function* () {
    let raw: any
    try {
      raw = valueOrThunk()
    } catch (err) {
      return yield* Effect.fail(err instanceof Error ? err : new Error(String(err)))
    }
    if (raw && typeof raw === "object" && typeof raw.then === "function") {
      return yield* Effect.tryPromise({
        try: () => raw as Promise<T>,
        catch: (err) => (err instanceof Error ? err : new Error(String(err))),
      })
    }
    if (raw && typeof raw === "object" && typeof raw.pipe === "function") {
      return yield* (raw as Effect.Effect<T, unknown>).pipe(
        Effect.catch((err) => Effect.fail(err instanceof Error ? err : new Error(String(err)))),
      )
    }
    return raw as T
  })
}

/** Walk OpenCode's first-class `parentID` chain nearest-first via `ctx.session.get` (cycle-checked). */
export function gatherSessionChain(
  ctx: any,
  sessionID: unknown,
): Effect.Effect<{ chain: string[]; directory: string | null }, Error> {
  return Effect.gen(function* () {
    if (typeof sessionID !== "string" || !sessionID) {
      return yield* Effect.fail(new Error("missing or non-string sessionID"))
    }
    if (!ctx?.session || typeof ctx.session.get !== "function") {
      return yield* Effect.fail(new Error("ctx.session.get is unavailable"))
    }
    const seen = new Set<string>()
    const chain: string[] = []
    let current: string | undefined = sessionID
    let directory: string | null = null
    while (current) {
      if (seen.has(current)) {
        return yield* Effect.fail(new Error(`session parentID cycle at ${current}`))
      }
      seen.add(current)
      chain.push(current)
      const session = unwrap(yield* asEffect<any>(() => ctx.session.get({ sessionID: current })))
      if (!record(session) || session.id !== current) {
        return yield* Effect.fail(new Error(`ctx.session.get(${current}) returned malformed session`))
      }
      if (chain.length === 1) {
        const locDir = record(session.location) && typeof session.location.directory === "string" ? session.location.directory : null
        const rawDir = typeof session.directory === "string" ? session.directory : null
        directory = locDir ?? rawDir
      }
      const parent = session.parentID
      if (parent === undefined || parent === null || parent === "") break
      if (typeof parent !== "string") {
        return yield* Effect.fail(new Error(`session ${current} has non-string parentID`))
      }
      current = parent
    }
    return { chain, directory }
  })
}

export function bridge(request: unknown, options: { run?: typeof invokeScopedJSON; scriptPath?: string } = {}): Effect.Effect<any, Error> {
  const run = options.run ?? invokeScopedJSON
  const scriptPath = options.scriptPath ?? join(sourceRoot(), "scripts", "oc_delete_guard.py")
  return asEffect<any>(() => run("python3", [scriptPath, "bridge"], request))
}

function registerToolHook(ctx: any, name: string, callback: any): Effect.Effect<any, Error> {
  const raw = ctx.tool.hook(name, callback)
  if (raw && typeof raw === "object" && typeof raw.then === "function") {
    return Effect.tryPromise({
      try: () => raw,
      catch: (err) => (err instanceof Error ? err : new Error(String(err))),
    })
  }
  return raw
}

// @beacon[
//   id=delete-guard@effectDeleteGuard,
//   slice_labels=opc-claude-seats,opc-delete-guard,opc-opencode-sessions,
//   kind=ast,
//   comment=Effect-native execute.before direct Tool.Error delete guard: checks PREFILTER on shell calls, reads static mode fail-closed from config/delete-guard.json, gathers OpenCode's first-class parentID chain via ctx.session.get, invokes scripts/oc_delete_guard.py bridge through runScopedJSON with zero local deadlines, rejects directly with Tool.Error in enforce mode on deny or any read/parse/bridge error, and logs visibly in shadow and every mode.,
// ]
export function effectDeleteGuard(ctx: any, options: any = {}) {
  const readCurrentMode = options.mode ?? (() => readMode(options.configPath))
  const callBridge = options.bridge ?? ((request: unknown) => bridge(request, options))

  return Effect.gen(function* () {
    yield* registerToolHook(ctx, "execute.before", (event: any) =>
      Effect.gen(function* () {
        if (!event || event.tool !== "shell") return
        const input = record(event.input) ? event.input : {}
        const command = input.command ?? input.cmd
        if (typeof command !== "string" || !PREFILTER.test(command)) return

        const modeResult = yield* asEffect<string>(() => readCurrentMode()).pipe(
          Effect.map((mode) => ({ ok: true as const, mode })),
          Effect.catch((err) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
        )
        if (!modeResult.ok || !MODES.has(modeResult.mode)) {
          const reason = modeResult.ok ? `invalid mode ${JSON.stringify(modeResult.mode)}` : modeResult.reason
          console.warn(`delete-guard: cannot read mode (${reason}); failing closed`)
          return yield* Effect.fail(
            new Tool.Error({
              message: `Refused by the delete guard: cannot read config/delete-guard.json (${reason}). Nothing in this command ran.`,
            }),
          )
        }
        const current = modeResult.mode
        if (current === "off") return

        const sessionResult = yield* gatherSessionChain(ctx, event.sessionID).pipe(
          Effect.map((info) => ({ ok: true as const, info })),
          Effect.catch((err) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
        )
        if (!sessionResult.ok) {
          console.warn(`delete-guard [${current}]: cannot read session chain (${sessionResult.reason})`)
          if (current === "enforce") {
            return yield* Effect.fail(
              new Tool.Error({
                message: `Refused by the delete guard: cannot verify session lineage (${sessionResult.reason}). Nothing in this command ran.`,
              }),
            )
          }
          return
        }

        const cwd = startFolder(input.workdir ?? input.cwd, sessionResult.info.directory ?? ctx.location?.directory)
        const request = {
          command,
          cwd,
          session: event.sessionID,
          chain: sessionResult.info.chain,
          backend: "opencode",
        }

        const bridgeResult = yield* asEffect<any>(() => callBridge(request)).pipe(
          Effect.map((answer) => ({ ok: true as const, answer })),
          Effect.catch((err) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
        )
        if (!bridgeResult.ok || !record(bridgeResult.answer) || typeof bridgeResult.answer.deny !== "boolean") {
          const reason = bridgeResult.ok ? "malformed bridge response" : bridgeResult.reason
          console.warn(`delete-guard [${current}]: bridge failed (${reason})`)
          if (current === "enforce") {
            return yield* Effect.fail(new Tool.Error({ message: `${BRIDGE_FAILED} (${reason})` }))
          }
          return
        }

        const answer = bridgeResult.answer
        if (answer.deny === true) {
          const message = typeof answer.message === "string" && answer.message ? answer.message : BRIDGE_FAILED
          console.warn(`delete-guard [${current}]: ${answer.outcome ?? "refused"}: ${message}`)
          if (current === "enforce") {
            return yield* Effect.fail(new Tool.Error({ message }))
          }
          return
        }

        if (typeof answer.outcome === "string" && answer.outcome !== "pass") {
          console.warn(`delete-guard [${current}]: ${answer.outcome}`)
        }
      }),
    )
  })
}

const DeleteGuardPlugin = { id: "opencode-companion.delete-guard", effect: effectDeleteGuard }
export default DeleteGuardPlugin
