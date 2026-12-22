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
import { Effect, Fiber, Stream } from "effect"
import { stableEntry } from "./source-context.ts"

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

export interface TurnFailureNoticeOptions {
  readonly run?: TurnFailureRunner
  readonly ocSh?: string
  readonly baseEnv?: NodeJS.ProcessEnv
  readonly logError?: (message: string) => void
}

const isRecord = (value: unknown): value is Record<string, any> =>
  value !== null && typeof value === "object" && !Array.isArray(value)

const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error))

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
}

function createObserver() {
  const owners = new Map<symbol, OwnerEntry>()
  const seenSet = new Set<string>()
  const seenQueue: string[] = []
  let activeToken: symbol | null = null
  let activeFiber: any | null = null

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
    const logError = options.logError ?? ((msg: string) => console.error(msg))
    return Effect.gen(function* () {
      const ocSh = options.ocSh ?? stableEntry("scripts/oc.sh")
      const childEnv = yield* buildHookSessionEnv(payload.session_id, options.baseEnv)
      yield* run("bash", [ocSh, "room", "report-turn-failure", "--json"], payload, childEnv)
    }).pipe(
      Effect.catch((err) =>
        Effect.sync(() => {
          logError(
            `turn-failure-notice: bridge failed for ${payload.session_id} (${payload.event_id}): ${errorText(err)}`,
          )
        }),
      ),
    )
  }

  const startFeed = (token: symbol, entry: OwnerEntry): Effect.Effect<void> =>
    Effect.gen(function* () {
      const logError = entry.options.logError ?? ((msg: string) => console.error(msg))
      const stream = entry.ctx?.event?.subscribe?.({ types: ["session.execution.failed"] })
      if (!stream) {
        logError("turn-failure-notice: ctx.event.subscribe returned no stream")
        return
      }
      const consume = Stream.runForEach((event: unknown) => handleEvent(event, entry.options))(stream).pipe(
        Effect.catch((err) =>
          Effect.sync(() => {
            logError(`turn-failure-notice: event stream failed: ${errorText(err)}`)
          }),
        ),
      )
      activeToken = token
      activeFiber = yield* Effect.forkDetach(consume)
    })

  const observer = {
    attach(ctx: any, options: TurnFailureNoticeOptions): Effect.Effect<symbol> {
      return Effect.gen(function* () {
        const token = Symbol("turn-failure-location")
        const entry: OwnerEntry = { ctx, options }
        owners.set(token, entry)
        if (activeToken === null) {
          yield* startFeed(token, entry)
        }
        return token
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
          yield* Fiber.interrupt(prevFiber)
        }
        const next = owners.entries().next()
        if (!next.done) {
          const [nextToken, nextEntry] = next.value
          yield* startFeed(nextToken, nextEntry)
        } else if (globalState[OBSERVER_KEY] === observer) {
          delete globalState[OBSERVER_KEY]
        }
      })
    },
  }
  return observer
}

export function effectTurnFailureNotice(ctx: any, options: TurnFailureNoticeOptions = {}) {
  return Effect.gen(function* () {
    const observer = globalState[OBSERVER_KEY] ?? (globalState[OBSERVER_KEY] = createObserver())
    const token = yield* observer.attach(ctx, options)
    yield* Effect.addFinalizer(() => observer.detach(token))
  })
}

// @beacon[
//   id=opc-plugin@TurnFailureNoticePlugin,
//   slice_labels=opc-proxy-plugins,opc-opencode-sessions,opc-session-lifecycle,
//   kind=ast,
//   comment=Process-singleton Effect plugin subscribing strictly to OpenCode Bus session.execution.failed (volatile immediate best-effort) with 256-entry FIFO dedup, bridging validated failure payloads into oc.sh room report-turn-failure --json through runScopedJSON and clean O21 opencodeSessionEnv(sessionID) with zero auto-close; current Before defect ([ap:3DT500]): detach() inside Scope.close inherits the closing Location's ambient Location.Service so handoff startFeed is filtered by Bus.local() to that closed Location (dropping other Locations), overlapping reloads retain the old observer closure, and errors log only via console.error.,
// ]
const TurnFailureNoticePlugin = {
  id: "opencode-companion.turn-failure-notice",
  effect: (ctx: any) => effectTurnFailureNotice(ctx),
}

export default TurnFailureNoticePlugin
