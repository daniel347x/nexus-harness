/**
 * Effect-native delete guard on OpenCode's shell tool.
 *
 * A shell command holding a delete token (`PREFILTER`) gathers the session's own `parentID` chain
 * nearest-first via `ctx.session.get` (cycle-checked, zero launch-metadata reads) and runs
 * `scripts/oc_delete_guard.py bridge` through `plugins/index.ts`'s Effect-native `runScopedJSON`
 * with a clean single-identity `OPENCODE_SESSION_ID = event.sessionID` child env (locked O21 route,
 * Desk D-899 rev 1 / packet-so-r22; zero local subprocess deadlines; fiber interruption kills `-pgid`
 * and reaps uninterruptibly) and native `call_id` (`event.id ?? event.callID`) forwarding so denied
 * operations commit one `delete-guard:<session>:<call_id>` notice to `role:desk` via existing I-3.
 *
 * Live mode (`off` | `shadow` | `enforce`, or `not known` enforcing fail-closed) is read strictly
 * through the bridge via O0's `Room.delete_guard_mode()` (single pipeline; zero local mode file).
 * Rejections fail directly in `execute.before` via `Tool.Error` on the call's own id (direct and
 * nested `tool.call` invocations alike) whenever the bridge denies or fails, while logging visibly
 * on shadow/non-pass outcomes.
 */
import { homedir } from "node:os"
import { join, posix } from "node:path"
import { Effect } from "effect"
import { Tool } from "@opencode/plugin/effect"
import { sourceRoot } from "./source-context.ts"

/** scripts/claude_headless/delete_guard.py's PREFILTER, character for character (test_delete_guard.mjs checks). */
export const PREFILTER = /\brm\b|rmdir|-delete|rmtree|rimraf|\bclean\b|worktree\s+remove|--delete|Remove-Item|\brd\s|rmSync|fs\.rm/i

export const BRIDGE_FAILED =
  "Refused by the delete guard: this command holds a delete, and the guard's check could not " +
  "run (its bridge failed), so it is refused rather than allowed unread. Nothing in this command ran. Delete only " +
  "inside your own scratch or worktree, or ask Desk via `oc.sh ask \"role:desk\"`."

const record = (value: unknown): value is Record<string, any> =>
  value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => (record(value) && "data" in value ? value.data : value)
const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error))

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

function invokeScopedJSON(
  command: string,
  args: readonly string[],
  stdinPayload?: unknown,
  env?: NodeJS.ProcessEnv,
): Effect.Effect<any, Error> {
  return Effect.gen(function* () {
    const mod = yield* Effect.tryPromise({
      try: () => import("./index.ts"),
      catch: (err) => (err instanceof Error ? err : new Error(String(err))),
    })
    return yield* mod.runScopedJSON(command, args, stdinPayload, env)
  })
}

function buildHookSessionEnv(
  sessionID: unknown,
  baseEnv?: NodeJS.ProcessEnv,
): Effect.Effect<NodeJS.ProcessEnv, Error> {
  return Effect.gen(function* () {
    const mod = yield* Effect.tryPromise({
      try: () => import("./index.ts"),
      catch: (err) => (err instanceof Error ? err : new Error(String(err))),
    })
    return mod.opencodeSessionEnv(sessionID, baseEnv)
  })
}

function asEffect<T>(thunk: () => Effect.Effect<T, unknown>): Effect.Effect<T, Error> {
  return Effect.gen(function* () {
    let eff: Effect.Effect<T, unknown>
    try {
      eff = thunk()
    } catch (err) {
      return yield* Effect.fail(err instanceof Error ? err : new Error(String(err)))
    }
    return yield* eff.pipe(
      Effect.catch((err) => Effect.fail(err instanceof Error ? err : new Error(String(err)))),
    )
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

export function bridge(
  request: unknown,
  options: { run?: typeof invokeScopedJSON; scriptPath?: string; env?: NodeJS.ProcessEnv } = {},
): Effect.Effect<any, Error> {
  const run = options.run ?? invokeScopedJSON
  const scriptPath = options.scriptPath ?? join(sourceRoot(), "scripts", "oc_delete_guard.py")
  return asEffect<any>(() => run("python3", [scriptPath, "bridge"], request, options.env))
}

// @beacon[
//   id=delete-guard@effectDeleteGuard,
//   slice_labels=opc-claude-seats,opc-delete-guard,opc-opencode-sessions,
//   kind=ast,
//   comment=Effect-native execute.before direct Tool.Error delete guard: checks PREFILTER on shell calls, gathers OpenCode's first-class parentID chain via ctx.session.get, forwards command/cwd/session/chain/call_id (and unknown_coverage context on chain failure) with a clean single-identity OPENCODE_SESSION_ID child env (locked O21 route, Desk D-899 rev 1) to scripts/oc_delete_guard.py bridge through runScopedJSON so O0 N-3 Room.delete_guard_mode() and I-3 call-ID denial notices run in one pipeline, fails closed with Tool.Error on deny or bridge failure, and logs visibly on non-pass or unsent-notice outcomes.,
// ]
export function effectDeleteGuard(ctx: any, options: any = {}) {
  const callBridge =
    options.bridge ??
    ((request: unknown, env?: NodeJS.ProcessEnv) => bridge(request, { ...options, env }))

  return Effect.gen(function* () {
    yield* ctx.tool.hook("execute.before", (event: any) =>
      Effect.gen(function* () {
        if (!event || event.tool !== "shell") return
        const input = record(event.input) ? event.input : {}
        const command = input.command ?? input.cmd
        if (typeof command !== "string" || !PREFILTER.test(command)) return

        const callId =
          typeof event.id === "string" && event.id.trim()
            ? event.id.trim()
            : typeof event.callID === "string" && event.callID.trim()
              ? event.callID.trim()
              : null

        const envResult = yield* buildHookSessionEnv(event.sessionID, options.baseEnv).pipe(
          Effect.map((env) => ({ ok: true as const, env })),
          Effect.catch((err) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
        )
        if (!envResult.ok) {
          console.warn(`delete-guard [not known]: session env setup failed (${envResult.reason})`)
          return yield* Effect.fail(new Tool.Error({ message: `${BRIDGE_FAILED} (${envResult.reason})` }))
        }

        const sessionResult = yield* gatherSessionChain(ctx, event.sessionID).pipe(
          Effect.map((info) => ({ ok: true as const, info })),
          Effect.catch((err) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
        )

        let request: Record<string, unknown>
        if (sessionResult.ok) {
          const cwd = startFolder(input.workdir ?? input.cwd, sessionResult.info.directory ?? ctx.location?.directory)
          request = {
            command,
            cwd,
            session: event.sessionID,
            chain: sessionResult.info.chain,
            backend: "opencode",
            call_id: callId,
          }
        } else {
          console.warn(`delete-guard: cannot read session chain (${sessionResult.reason})`)
          const cwd = startFolder(input.workdir ?? input.cwd, ctx.location?.directory)
          request = {
            command,
            cwd,
            session: typeof event.sessionID === "string" ? event.sessionID : null,
            chain: null,
            context: { coverage: "unknown_coverage", message: sessionResult.reason },
            backend: "opencode",
            call_id: callId,
          }
        }

        const bridgeResult = yield* asEffect<any>(() => callBridge(request, envResult.env)).pipe(
          Effect.map((answer) => ({ ok: true as const, answer })),
          Effect.catch((err) => Effect.succeed({ ok: false as const, reason: errorText(err) })),
        )
        if (!bridgeResult.ok || !record(bridgeResult.answer) || typeof bridgeResult.answer.deny !== "boolean") {
          const reason = bridgeResult.ok ? "malformed bridge response" : bridgeResult.reason
          console.warn(`delete-guard [not known]: bridge failed (${reason})`)
          return yield* Effect.fail(new Tool.Error({ message: `${BRIDGE_FAILED} (${reason})` }))
        }

        const answer = bridgeResult.answer
        const modeLabel = typeof answer.mode === "string" && answer.mode ? answer.mode : "not known"
        if (answer.deny === true) {
          const message = typeof answer.message === "string" && answer.message ? answer.message : BRIDGE_FAILED
          if (record(answer.notice) && answer.notice.sent === false) {
            const detail = [answer.notice.status, answer.notice.code, answer.notice.message]
              .filter((part) => typeof part === "string" && part.trim())
              .join(": ")
            console.warn(`delete-guard [${modeLabel}]: denial notice not sent (${detail || "unknown"})`)
          }
          console.warn(`delete-guard [${modeLabel}]: ${answer.outcome ?? "refused"}: ${message}`)
          return yield* Effect.fail(new Tool.Error({ message }))
        }

        if (typeof answer.outcome === "string" && answer.outcome !== "pass" && answer.outcome !== "off") {
          console.warn(`delete-guard [${modeLabel}]: ${answer.outcome}`)
        }
      }),
    )
  })
}

const DeleteGuardPlugin = { id: "opencode-companion.delete-guard", effect: effectDeleteGuard }
export default DeleteGuardPlugin
