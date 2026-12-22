/**
 * turn-failure-notice.ts — Effect-native OpenCode plugin bridging terminal execution failures into Room.
 *
 * Maintains ONE process-singleton subscription across all loaded OpenCode locations via
 * `Symbol.for("opencode-companion.turn-failure-notice.observer")`, subscribing strictly to
 * `ctx.event.subscribe({ types: ["session.execution.failed"] })` (never retry, interrupted, or succeeded).
 *
 * OpenCode's local plugin bus (`persist: false`) is a volatile live channel: this bridge is immediate
 * best-effort backed by Room's persisted live read (`SessionMessage.Idle`) and O22 deadlines/cutoffs.
 * Never auto-closes sessions, never writes `messages.reply_error`, and never crashes OpenCode's stream.
 */
import * as EffectMod from "effect"
import { Effect } from "effect"
import { pluginDir, stableEntry } from "./source-context.ts"

const OBSERVER_KEY = Symbol.for("opencode-companion.turn-failure-notice.observer")
const DEDUP_LIMIT = 256
const EVENT_ID_RE = /^evt_\S+$/
const SESSION_ID_RE = /^ses_\S+$/

const globalState = globalThis as Record<PropertyKey, any>

export interface TurnFailurePayload {
  readonly session_id: string
  readonly event_id: string
  readonly created_ms: number
  readonly error: {
    readonly type: string
    readonly message: string
    readonly status: number | null
    readonly retry_after_ms: number | null
  }
}

export type TurnFailureRunner = (
  command: string,
  args: readonly string[],
  stdinPayload?: unknown,
  env?: NodeJS.ProcessEnv,
) => Effect.Effect<any, Error>

export type TurnFailureObserverState = "observing" | "stream_ended" | "stream_error" | "retired"

export interface TurnFailureObserverError {
  readonly at_ms: number
  readonly kind: "stream" | "bridge"
  readonly message: string
}

export interface TurnFailureObserverStatus {
  readonly state: TurnFailureObserverState
  readonly plugin_dir: string
  readonly owner_count: number
  readonly last_error: TurnFailureObserverError | null
}

export interface TurnFailureNoticeOptions {
  readonly run?: TurnFailureRunner
  readonly ocSh?: string
  readonly baseEnv?: NodeJS.ProcessEnv
  readonly logError?: (message: string) => void
  readonly pluginDir?: string
}

const isRecord = (value: unknown): value is Record<string, any> =>
  value !== null && typeof value === "object" && !Array.isArray(value)

const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error))

const causeText = (cause: unknown): string => {
  try {
    const squashed = EffectMod.Cause.squash(cause as any)
    if (squashed instanceof Error && squashed.message) return squashed.message
    if (typeof squashed === "string" && squashed) return squashed
  } catch {}
  try {
    const pretty = EffectMod.Cause.pretty(cause as any)
    if (typeof pretty === "string" && pretty.trim()) return pretty.trim()
  } catch {}
  return errorText(cause)
}

const emitErrorLog = (options: TurnFailureNoticeOptions, message: string): Effect.Effect<void> =>
  options.logError
    ? Effect.sync(() => {
        options.logError!(message)
      })
    : Effect.logError(message)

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
  sessionID: string,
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

export function extractTurnFailurePayload(event: unknown): TurnFailurePayload | null {
  if (!isRecord(event) || event.type !== "session.execution.failed") return null
  const eventID = event.id
  if (typeof eventID !== "string" || !EVENT_ID_RE.test(eventID)) return null
  const created = event.created
  if (typeof created !== "number" || !Number.isFinite(created)) return null

  const data = event.data
  if (!isRecord(data)) return null
  const sessionID = data.sessionID
  if (typeof sessionID !== "string" || !SESSION_ID_RE.test(sessionID)) return null

  const err = data.error
  if (!isRecord(err)) return null
  const errType = err.type
  if (typeof errType !== "string" || !errType.trim()) return null
  const errMessage = err.message
  if (typeof errMessage !== "string") return null

  let status: number | null = null
  if (err.status !== undefined && err.status !== null) {
    if (typeof err.status !== "number" || !Number.isInteger(err.status) || err.status < 100 || err.status > 599) {
      return null
    }
    status = err.status
  }

  let retryAfterMs: number | null = null
  if (err.retryAfterMs !== undefined && err.retryAfterMs !== null) {
    if (typeof err.retryAfterMs !== "number" || !Number.isFinite(err.retryAfterMs) || err.retryAfterMs < 0) {
      return null
    }
    retryAfterMs = err.retryAfterMs
  }

  return {
    session_id: sessionID,
    event_id: eventID,
    created_ms: created,
    error: {
      type: errType.trim(),
      message: errMessage,
      status,
      retry_after_ms: retryAfterMs,
    },
  }
}

interface OwnerEntry {
  readonly ctx: any
  readonly options: TurnFailureNoticeOptions
  readonly loadContext: any
}

function createObserver(observerPluginDir: string) {
  const owners = new Map<symbol, OwnerEntry>()
  const seenSet = new Set<string>()
  const seenQueue: string[] = []
  let activeToken: symbol | null = null
  let activeFiber: any | null = null
  let retired = false
  let state: TurnFailureObserverState = "observing"
  let lastError: TurnFailureObserverError | null = null

  const rememberEvent = (eventID: string): boolean => {
    if (seenSet.has(eventID)) return false
    seenSet.add(eventID)
    seenQueue.push(eventID)
    if (seenQueue.length > DEDUP_LIMIT) {
      const oldest = seenQueue.shift()
      if (oldest !== undefined) seenSet.delete(oldest)
    }
    return true
  }

  const handleEvent = (event: unknown, options: TurnFailureNoticeOptions): Effect.Effect<void> => {
    const payload = extractTurnFailurePayload(event)
    if (!payload) return Effect.void
    if (!rememberEvent(payload.event_id)) return Effect.void

    const run = options.run ?? invokeScopedJSON
    return Effect.gen(function* () {
      const ocSh = options.ocSh ?? stableEntry("scripts/oc.sh")
      const childEnv = yield* buildHookSessionEnv(payload.session_id, options.baseEnv)
      yield* run("bash", [ocSh, "room", "report-turn-failure", "--json"], payload, childEnv)
    }).pipe(
      Effect.catchCause((cause) => {
        if (EffectMod.Cause.hasInterruptsOnly(cause)) return Effect.failCause(cause)
        const msg = `turn-failure-notice: bridge failed for ${payload.session_id} (${payload.event_id}): ${causeText(cause)}`
        lastError = { at_ms: Date.now(), kind: "bridge", message: msg }
        return emitErrorLog(options, msg)
      }),
    )
  }

  const startFeed = (token: symbol, entry: OwnerEntry): Effect.Effect<void> =>
    Effect.gen(function* () {
      const stream = entry.ctx?.event?.subscribe?.({ types: ["session.execution.failed"] })
      if (!stream) {
        const msg = "turn-failure-notice: ctx.event.subscribe returned no stream"
        activeToken = token
        activeFiber = null
        state = "stream_error"
        lastError = { at_ms: Date.now(), kind: "stream", message: msg }
        yield* emitErrorLog(entry.options, msg).pipe(Effect.updateContext(() => entry.loadContext))
        return
      }
      let feedExited = false
      activeToken = token
      state = "observing"
      const consume = EffectMod.Stream.runForEach((event: unknown) => handleEvent(event, entry.options))(stream).pipe(
        Effect.onExit((exit) => {
          feedExited = true
          if (retired || activeToken !== token) return Effect.void
          activeFiber = null
          if (EffectMod.Exit.isSuccess(exit)) {
            state = "stream_ended"
            return Effect.void
          }
          if (EffectMod.Cause.hasInterruptsOnly(exit.cause)) return Effect.void
          const msg = `turn-failure-notice: event stream failed: ${causeText(exit.cause)}`
          lastError = { at_ms: Date.now(), kind: "stream", message: msg }
          state = "stream_error"
          return emitErrorLog(entry.options, msg)
        }),
        Effect.catchCause((cause) => (EffectMod.Cause.hasInterruptsOnly(cause) ? Effect.failCause(cause) : Effect.void)),
        Effect.updateContext(() => entry.loadContext),
      )
      const fiber = yield* Effect.forkDetach(consume)
      if (!feedExited && !retired && activeToken === token) {
        activeFiber = fiber
      }
    })

  const observer = {
    pluginDir: observerPluginDir,
    get retired(): boolean {
      return retired
    },
    status(): TurnFailureObserverStatus {
      return {
        state,
        plugin_dir: observerPluginDir,
        owner_count: owners.size,
        last_error: lastError ? { ...lastError } : null,
      }
    },
    attach(ctx: any, options: TurnFailureNoticeOptions): Effect.Effect<symbol> {
      return Effect.gen(function* () {
        const token = Symbol("turn-failure-location")
        const loadContext = yield* Effect.context()
        const entry: OwnerEntry = { ctx, options, loadContext }
        owners.set(token, entry)
        if (activeToken === null && !retired) {
          yield* startFeed(token, entry)
        }
        return token
      })
    },
    retire(): Effect.Effect<void> {
      return Effect.gen(function* () {
        retired = true
        state = "retired"
        const prevFiber = activeFiber
        activeToken = null
        activeFiber = null
        if (prevFiber) {
          yield* EffectMod.Fiber.interrupt(prevFiber)
        }
      })
    },
    detach(token: symbol): Effect.Effect<void> {
      return Effect.gen(function* () {
        if (!owners.delete(token)) return
        if (activeToken !== token) return
        const prevFiber = activeFiber
        activeToken = null
        activeFiber = null
        if (prevFiber) {
          yield* EffectMod.Fiber.interrupt(prevFiber)
        }
        if (retired) return
        const next = owners.entries().next()
        if (!next.done) {
          const [nextToken, nextEntry] = next.value
          yield* startFeed(nextToken, nextEntry)
        } else {
          retired = true
          state = "retired"
          if (globalState[OBSERVER_KEY] === observer) {
            delete globalState[OBSERVER_KEY]
          }
        }
      })
    },
  }
  return observer
}

export function getTurnFailureObserverStatus(): TurnFailureObserverStatus | null {
  const observer = globalState[OBSERVER_KEY]
  if (!observer || typeof observer.status !== "function") return null
  return observer.status()
}

export function effectTurnFailureNotice(ctx: any, options: TurnFailureNoticeOptions = {}) {
  return Effect.gen(function* () {
    const currentPluginDir = options.pluginDir ?? pluginDir()
    const existing = globalState[OBSERVER_KEY]
    const reuse = Boolean(existing && existing.pluginDir === currentPluginDir && !existing.retired)
    const observer = reuse ? existing : createObserver(currentPluginDir)
    if (!reuse) {
      globalState[OBSERVER_KEY] = observer
    }
    const token = yield* observer.attach(ctx, options)
    if (!reuse && typeof existing?.retire === "function") {
      yield* existing.retire()
    }
    yield* Effect.addFinalizer(() => observer.detach(token))
  })
}

// @beacon[
//   id=opc-plugin@TurnFailureNoticePlugin,
//   slice_labels=opc-proxy-plugins,opc-opencode-sessions,opc-session-lifecycle,
//   kind=ast,
//   comment=Process-singleton best-effort session.execution.failed bridge capturing Plugin.load Effect.context() on attach and restoring via Effect.updateContext in startFeed, pluginDir-bound snapshot takeover with retire(), Effect.logError logging, and terminal-aware getTurnFailureObserverStatus() (state, plugin_dir, owner_count, last_error); volatile handoff gaps tolerated.,
// ]
const TurnFailureNoticePlugin = {
  id: "opencode-companion.turn-failure-notice",
  effect: (ctx: any) => effectTurnFailureNotice(ctx),
}

export default TurnFailureNoticePlugin
