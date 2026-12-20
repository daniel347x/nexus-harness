/**
 * context-status.ts — Effect-native OpenCode plugin: the `context_status` tool.
 *
 * Reads this session's context facts solely through Unit 2's one Room door
 * (`oc.sh room session <id> --json`), executed via `plugins/index.ts`'s Effect-native
 * `runScopedJSON` (zero local deadlines; fiber interruption SIGKILLs `-pgid` and reaps
 * uninterruptibly) and `stableEntry("scripts/oc.sh")`.
 *
 * Architecture rules (Unit 9 U9-P2 / Design §6.4 / [ap:OTCZEW] Split A):
 *   - One door: on OpenCode reads Room's bounded `live_context` overlay (`model`, `tokens`,
 *     `window`, `window_basis`, `measured_at`) plus optional stored `context_target` and
 *     optional `last_turn_outcome`; on non-OpenCode engines reads flat stored `model`,
 *     `context_tokens`, `context_window`, `context_at`, and `context_target`.
 *   - Honest `not known`: every `null`/absent fact renders `not known`, never `0 / OK`
 *     or a `1M` default; when tokens, window, or target is not known, verdict is `NOT KNOWN`.
 *     Missing `live_context` on OpenCode (mixed-version Room) degrades honestly to `NOT KNOWN`.
 *   - Named refusals: door transport/subprocess failure, malformed JSON/fields, Room
 *     `{ok: false}` errors, missing `sessionID`, and invalid call arguments fail loudly via
 *     `Tool.Error` while preserving current UTC and New York clocks in metadata.
 *   - `config/context_profiles.json` is target policy only: exact case-insensitive membership
 *     in non-fallback `row.ids` (stripping `#variant`, matching full `provider/model` then bare
 *     model id), never regex matching, never fallback rows, never static window ceilings, and
 *     never code default fractions. No output reserve is subtracted from the true window.
 */

import { Effect } from "effect"
import { Tool } from "@opencode/plugin/effect"
import { loadContextProfiles } from "./companion-schema.ts"
import { stableEntry } from "./source-context.ts"

export interface ContextProfile {
  readonly name: string
  readonly ids?: readonly string[]
  readonly conductor?: number
  readonly handoff?: number
  readonly land_by?: number
  readonly handoff_tokens?: number
  readonly land_by_tokens?: number
  readonly note?: string
  readonly fallback?: boolean
}

interface IndexedProfile extends ContextProfile {
  readonly idSet: ReadonlySet<string>
}

export type ScopedRunner = (command: string, args: readonly string[]) => Effect.Effect<any, Error>

export interface ContextStatusOptions {
  readonly run?: ScopedRunner
  readonly ocSh?: string
}

export interface ClockReading {
  readonly utc: string
  readonly local: string
  readonly timezone: string
}

type TargetKey = "conductor" | "handoff" | "land_by"
type VerdictKind = "LAND" | "HANDOFF"

const WORKER_ROLES: ReadonlySet<string> = new Set([
  "worker",
  "helper",
  "seat",
  "base",
  "relay-leg",
  "relay-auditor",
  "desk-run",
  "desk-explain",
  "desk-grill",
  "manager_fork",
  "conductor_fork",
])

const PRIMARY_ROLES: ReadonlySet<string> = new Set([
  "manager",
  "manager_sub",
  "primary",
  "standing",
  "inbox",
  "desk",
  "allocator",
])

const isRecord = (value: unknown): value is Record<string, any> =>
  value !== null && typeof value === "object" && !Array.isArray(value)

const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error))

const n = (value: number): string => value.toLocaleString("en-US")

function validFraction(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0 && value <= 1 ? value : null
}

function validPositiveNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null
}

function formatInstant(instant: Date): ClockReading {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
      timeZoneName: "short",
    })
      .formatToParts(instant)
      .map((part) => [part.type, part.value]),
  )
  return {
    utc: instant.toISOString(),
    local: `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second} ${parts.timeZoneName}`,
    timezone: "America/New_York",
  }
}

/** Read one current instant, independent of the older model call used to measure occupancy. */
function clockReading(): ClockReading {
  return formatInstant(new Date())
}

// @beacon[
//   id=opc-context@CONTEXT_PROFILES,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Module-load mirror of config/context_profiles.json for advisory targets: omit fallback rows and window, retain role fractions and optional token targets, and index exact ids; this is a projection of the shared file rather than another policy table.,
// ]
const CONTEXT_PROFILES: readonly IndexedProfile[] = (loadContextProfiles().profiles as ContextProfile[])
  .filter((row) => row.fallback !== true)
  .map((row) => ({
    name: row.name,
    ids: row.ids,
    conductor: row.conductor,
    handoff: row.handoff,
    land_by: row.land_by,
    handoff_tokens: row.handoff_tokens,
    land_by_tokens: row.land_by_tokens,
    note: row.note,
    fallback: false,
    idSet: new Set(
      (Array.isArray(row.ids) ? row.ids : [])
        .filter((id): id is string => typeof id === "string" && id.trim().length > 0)
        .map((id) => id.trim().toLowerCase()),
    ),
  }))

// @beacon[
//   id=auto-beacon@resolveProfile-uyqa,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Resolves a model to its config/context_profiles.json target-policy row strictly by exact case-insensitive membership in non-fallback row.ids (full provider/model or bare model id after stripping #variant), returning null on miss with zero regex, fallback-row, or window lookups.,
// ]
export function resolveProfile(model: string | null | undefined): ContextProfile | null {
  if (typeof model !== "string") return null
  const normalized = model.split("#")[0].trim().toLowerCase()
  if (!normalized) return null

  const exactFull = CONTEXT_PROFILES.find((row) => row.idSet.has(normalized))
  if (exactFull) return exactFull

  const slashIdx = normalized.indexOf("/")
  if (slashIdx > 0 && slashIdx < normalized.length - 1) {
    const bare = normalized.slice(slashIdx + 1).trim()
    if (bare) {
      const exactBare = CONTEXT_PROFILES.find((row) => row.idSet.has(bare))
      if (exactBare) return exactBare
    }
  }

  return null
}

function classifyRole(rawRole: string | null): { targetKey: TargetKey | null; verdictKind: VerdictKind | null } {
  if (rawRole === null) return { targetKey: null, verdictKind: null }
  const lowered = rawRole.toLowerCase()
  if (lowered === "conductor") return { targetKey: "conductor", verdictKind: "HANDOFF" }
  if (WORKER_ROLES.has(lowered)) return { targetKey: "land_by", verdictKind: "LAND" }
  if (PRIMARY_ROLES.has(lowered)) return { targetKey: "handoff", verdictKind: "HANDOFF" }
  return { targetKey: null, verdictKind: null }
}

function invokeScopedJSON(command: string, args: readonly string[]): Effect.Effect<any, Error> {
  return Effect.gen(function* () {
    const mod = yield* Effect.tryPromise({
      try: () => import("./index.ts"),
      catch: (err) => (err instanceof Error ? err : new Error(String(err))),
    })
    return yield* mod.runScopedJSON(command, args)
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

function toolRefusal(
  errorCode: string,
  detail: string,
  sessionID: string | null,
  clock: ClockReading,
  extra: Record<string, unknown> = {},
): Tool.Error {
  return new Tool.Error({
    message: `context_status refused (${errorCode}): ${detail}`,
    metadata: { ok: false, errorCode, sessionID, clock, ...extra },
  })
}

function parseOptionalString(
  data: Record<string, any>,
  key: string,
  sessionID: string,
  clock: ClockReading,
  label: string = `data.${key}`,
): { ok: true; value: string | null } | { ok: false; error: Tool.Error } {
  const raw = data[key]
  if (raw === null || raw === undefined) return { ok: true, value: null }
  if (typeof raw !== "string") {
    return {
      ok: false,
      error: toolRefusal("room_door_malformed", `${label} must be a string or null`, sessionID, clock),
    }
  }
  const trimmed = raw.trim()
  return { ok: true, value: trimmed.length > 0 ? trimmed : null }
}

function parseOptionalInt(
  data: Record<string, any>,
  key: string,
  minValue: number,
  sessionID: string,
  clock: ClockReading,
  label: string = `data.${key}`,
): { ok: true; value: number | null } | { ok: false; error: Tool.Error } {
  const raw = data[key]
  if (raw === null || raw === undefined) return { ok: true, value: null }
  if (typeof raw !== "number" || !Number.isInteger(raw) || raw < minValue) {
    return {
      ok: false,
      error: toolRefusal(
        "room_door_malformed",
        `${label} must be an integer >= ${minValue} or null`,
        sessionID,
        clock,
      ),
    }
  }
  return { ok: true, value: raw }
}

function parseOptionalTimestamp(
  data: Record<string, any>,
  key: string,
  sessionID: string,
  clock: ClockReading,
  label: string = `data.${key}`,
): { ok: true; value: number | string | null; display: string } | { ok: false; error: Tool.Error } {
  const raw = data[key]
  if (raw === null || raw === undefined) return { ok: true, value: null, display: "not known" }
  if (typeof raw === "number") {
    if (!Number.isFinite(raw)) {
      return {
        ok: false,
        error: toolRefusal("room_door_malformed", `${label} must be a finite number, string, or null`, sessionID, clock),
      }
    }
    const instant = new Date(raw * 1000)
    if (Number.isNaN(instant.getTime())) {
      return {
        ok: false,
        error: toolRefusal("room_door_malformed", `${label} epoch is out of range`, sessionID, clock),
      }
    }
    const formatted = formatInstant(instant)
    return { ok: true, value: raw, display: `${formatted.local} (${formatted.timezone}) · UTC: ${formatted.utc}` }
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim()
    if (!trimmed) {
      return {
        ok: false,
        error: toolRefusal("room_door_malformed", `${label} string must be non-empty`, sessionID, clock),
      }
    }
    return { ok: true, value: trimmed, display: trimmed }
  }
  return {
    ok: false,
    error: toolRefusal("room_door_malformed", `${label} must be a finite number, string, or null`, sessionID, clock),
  }
}

function parseOptionalLastTurnOutcome(
  data: Record<string, any>,
  sessionID: string,
  clock: ClockReading,
): { ok: true; value: Record<string, any> | null; failedLine: string | null } | { ok: false; error: Tool.Error } {
  const raw = data.last_turn_outcome
  if (raw === null || raw === undefined) return { ok: true, value: null, failedLine: null }
  if (!isRecord(raw)) {
    return {
      ok: false,
      error: toolRefusal("room_door_malformed", "data.last_turn_outcome must be an object or null", sessionID, clock),
    }
  }
  const outcome = typeof raw.outcome === "string" ? raw.outcome : null
  const state = typeof raw.state === "string" ? raw.state : null
  const source = typeof raw.source === "string" ? raw.source : null
  const id = typeof raw.id === "string" ? raw.id : null
  const parsedAt = parseOptionalTimestamp(raw, "at", sessionID, clock, "data.last_turn_outcome.at")
  if (!parsedAt.ok) return parsedAt
  const rawErr = isRecord(raw.error) ? raw.error : null
  const errorObj = rawErr
    ? {
        type: typeof rawErr.type === "string" ? rawErr.type : null,
        message: typeof rawErr.message === "string" ? rawErr.message : null,
        status: typeof rawErr.status === "number" && Number.isInteger(rawErr.status) ? rawErr.status : null,
        retry_after_ms:
          typeof rawErr.retry_after_ms === "number" && Number.isInteger(rawErr.retry_after_ms)
            ? rawErr.retry_after_ms
            : null,
      }
    : null
  const reason = typeof raw.reason === "string" ? raw.reason : null
  const copy = {
    state,
    source,
    outcome,
    id,
    at: parsedAt.value,
    error: errorObj,
    reason,
  }
  let failedLine: string | null = null
  if (outcome === "failed") {
    const errType = errorObj?.type?.trim() || "unknown"
    const errMessage = errorObj?.message?.trim() || "no detail"
    failedLine = `last turn outcome: failed (${errType}: ${errMessage}) at ${parsedAt.display}`
  }
  return { ok: true, value: copy, failedLine }
}

function parseOptionalTarget(
  data: Record<string, any>,
  sessionID: string,
  clock: ClockReading,
): { ok: true; value: number | null } | { ok: false; error: Tool.Error } {
  const raw = data.context_target
  if (raw === null || raw === undefined) return { ok: true, value: null }
  const frac = validFraction(raw)
  if (frac === null) {
    return {
      ok: false,
      error: toolRefusal(
        "room_door_malformed",
        "data.context_target must be a finite number in (0, 1] or null",
        sessionID,
        clock,
      ),
    }
  }
  return { ok: true, value: frac }
}

export function setupContextStatus(ctx: any, options: ContextStatusOptions = {}): Effect.Effect<void, any, any> {
  return Effect.gen(function* () {
    yield* ctx.tool.transform((editor: any) => {
      editor.add({
        name: "context_status",
        options: { codemode: false },
        description:
          "Call with NO arguments: reads this session's Room context facts (OpenCode live_context or stored Claude/Neon context columns, plus role, optional context_target, and failed last_turn_outcome) via oc.sh room session --json, reports measured occupancy against the true window with no output reserve, the current UTC and New York clocks, and a verdict against the exact-ids target policy (or explicit argument override). Reports 'not known' honestly when a fact is absent and refuses door or argument errors by name. Targets are advice, not walls: finish the thing in hand before landing or handing off; a human-directed full load under the target is pre-authorized.",
        input: {
          type: "object",
          properties: {
            threshold: {
              type: "number",
              description:
                "Override only; normally never passed. Target fraction in (0, 1] of the true window, replacing any stored context_target or exact-ids profile target.",
            },
            window_override: {
              type: "number",
              description:
                "Override only; normally never passed. Positive context window in tokens, replacing Room's stored context_window.",
            },
          },
          additionalProperties: false,
        },
        execute(input: any, context: any) {
          return Effect.gen(function* () {
            const clock = clockReading()

            const rawSessionID = context?.sessionID
            if (typeof rawSessionID !== "string" || !rawSessionID.trim()) {
              return yield* Effect.fail(
                toolRefusal("invalid_session_id", "context.sessionID must be a non-empty string", null, clock),
              )
            }
            const sessionID = rawSessionID.trim()

            if (input !== undefined && input !== null && !isRecord(input)) {
              return yield* Effect.fail(
                toolRefusal("invalid_argument", "input must be an object", sessionID, clock),
              )
            }
            const args = (input ?? {}) as { threshold?: unknown; window_override?: unknown }

            let thresholdArg: number | null = null
            if (args.threshold !== undefined) {
              thresholdArg = validFraction(args.threshold)
              if (thresholdArg === null) {
                return yield* Effect.fail(
                  toolRefusal(
                    "invalid_argument",
                    "threshold must be a finite number in (0, 1]",
                    sessionID,
                    clock,
                    { argument: "threshold" },
                  ),
                )
              }
            }

            let windowOverride: number | null = null
            if (args.window_override !== undefined) {
              windowOverride = validPositiveNumber(args.window_override)
              if (windowOverride === null) {
                return yield* Effect.fail(
                  toolRefusal(
                    "invalid_argument",
                    "window_override must be a finite positive number",
                    sessionID,
                    clock,
                    { argument: "window_override" },
                  ),
                )
              }
            }

            const ocSh = options.ocSh ?? stableEntry("scripts/oc.sh")
            const run = options.run ?? invokeScopedJSON

            const doorAttempt = yield* asEffect<unknown>(() =>
              run("bash", [ocSh, "room", "session", sessionID, "--json"]),
            ).pipe(
              Effect.map((answer: unknown) => ({ ok: true as const, answer })),
              Effect.catch((err: Error) => Effect.succeed({ ok: false as const, message: errorText(err) })),
            )
            if (!doorAttempt.ok) {
              return yield* Effect.fail(
                toolRefusal("room_door_failed", doorAttempt.message, sessionID, clock),
              )
            }

            const answer = doorAttempt.answer
            if (!isRecord(answer) || typeof answer.ok !== "boolean") {
              return yield* Effect.fail(
                toolRefusal("room_door_malformed", "door reply must be a JSON object with boolean ok", sessionID, clock),
              )
            }
            if (answer.ok !== true) {
              const errObj = isRecord(answer.error) ? answer.error : null
              const errorCode =
                errObj && typeof errObj.code === "string" && errObj.code.trim()
                  ? errObj.code.trim()
                  : "room_door_error"
              const errorMessage =
                errObj && typeof errObj.message === "string" && errObj.message.trim()
                  ? errObj.message.trim()
                  : typeof answer.error === "string" && answer.error.trim()
                    ? answer.error.trim()
                    : JSON.stringify(answer.error ?? "unknown error")
              return yield* Effect.fail(toolRefusal(errorCode, errorMessage, sessionID, clock))
            }
            if (!isRecord(answer.data)) {
              return yield* Effect.fail(
                toolRefusal("room_door_malformed", "door reply missing data object", sessionID, clock),
              )
            }

            const data = answer.data
            const parsedEngine = parseOptionalString(data, "engine", sessionID, clock)
            if (!parsedEngine.ok) return yield* Effect.fail(parsedEngine.error)
            const parsedRole = parseOptionalString(data, "role", sessionID, clock)
            if (!parsedRole.ok) return yield* Effect.fail(parsedRole.error)
            const parsedTarget = parseOptionalTarget(data, sessionID, clock)
            if (!parsedTarget.ok) return yield* Effect.fail(parsedTarget.error)
            const parsedLastTurnOutcome = parseOptionalLastTurnOutcome(data, sessionID, clock)
            if (!parsedLastTurnOutcome.ok) return yield* Effect.fail(parsedLastTurnOutcome.error)

            const engine = parsedEngine.value
            const rawRole = parsedRole.value
            const storedTarget = parsedTarget.value
            const lastTurnOutcome = parsedLastTurnOutcome.value
            const lastTurnOutcomeLine = parsedLastTurnOutcome.failedLine

            let model: string | null = null
            let contextTokens: number | null = null
            let contextWindow: number | null = null
            let contextAt: number | string | null = null
            let contextAtDisplay = "not known"
            let roomWindowSource = "room.session(context_window)"
            let liveMissingReason: string | null = null

            if (engine === "opencode") {
              const rawLive = data.live_context
              if (rawLive === null || rawLive === undefined) {
                liveMissingReason = "live_context not known (Room returned no live_context)"
              } else if (!isRecord(rawLive)) {
                return yield* Effect.fail(
                  toolRefusal("room_door_malformed", "data.live_context must be an object or null", sessionID, clock),
                )
              } else {
                const liveState = rawLive.state
                if (liveState !== "measured" && liveState !== "not_known") {
                  return yield* Effect.fail(
                    toolRefusal(
                      "room_door_malformed",
                      "data.live_context.state must be 'measured' or 'not_known'",
                      sessionID,
                      clock,
                    ),
                  )
                }
                const parsedLiveModel = parseOptionalString(rawLive, "model", sessionID, clock, "data.live_context.model")
                if (!parsedLiveModel.ok) return yield* Effect.fail(parsedLiveModel.error)
                const parsedLiveTokens = parseOptionalInt(rawLive, "tokens", 0, sessionID, clock, "data.live_context.tokens")
                if (!parsedLiveTokens.ok) return yield* Effect.fail(parsedLiveTokens.error)
                const parsedLiveWindow = parseOptionalInt(rawLive, "window", 1, sessionID, clock, "data.live_context.window")
                if (!parsedLiveWindow.ok) return yield* Effect.fail(parsedLiveWindow.error)
                const parsedLiveAt = parseOptionalTimestamp(rawLive, "measured_at", sessionID, clock, "data.live_context.measured_at")
                if (!parsedLiveAt.ok) return yield* Effect.fail(parsedLiveAt.error)
                const parsedBasis = parseOptionalString(rawLive, "window_basis", sessionID, clock, "data.live_context.window_basis")
                if (!parsedBasis.ok) return yield* Effect.fail(parsedBasis.error)
                const parsedReason = parseOptionalString(rawLive, "reason", sessionID, clock, "data.live_context.reason")
                if (!parsedReason.ok) return yield* Effect.fail(parsedReason.error)

                if (
                  liveState === "measured" &&
                  (parsedLiveModel.value === null ||
                    parsedLiveTokens.value === null ||
                    parsedLiveWindow.value === null ||
                    parsedLiveAt.value === null)
                ) {
                  return yield* Effect.fail(
                    toolRefusal(
                      "room_door_malformed",
                      "data.live_context with state='measured' must include model, tokens, window, and measured_at",
                      sessionID,
                      clock,
                    ),
                  )
                }

                model = parsedLiveModel.value
                contextTokens = parsedLiveTokens.value
                contextWindow = parsedLiveWindow.value
                contextAt = parsedLiveAt.value
                contextAtDisplay = parsedLiveAt.display
                roomWindowSource = `room.session(live_context:${parsedBasis.value ?? "unknown"})`
                if (liveState === "not_known") {
                  liveMissingReason = parsedReason.value ?? "live_context not known"
                }
              }
            } else {
              const parsedModel = parseOptionalString(data, "model", sessionID, clock)
              if (!parsedModel.ok) return yield* Effect.fail(parsedModel.error)
              const parsedTokens = parseOptionalInt(data, "context_tokens", 0, sessionID, clock)
              if (!parsedTokens.ok) return yield* Effect.fail(parsedTokens.error)
              const parsedWindow = parseOptionalInt(data, "context_window", 1, sessionID, clock)
              if (!parsedWindow.ok) return yield* Effect.fail(parsedWindow.error)
              const parsedContextAt = parseOptionalTimestamp(data, "context_at", sessionID, clock)
              if (!parsedContextAt.ok) return yield* Effect.fail(parsedContextAt.error)

              model = parsedModel.value
              contextTokens = parsedTokens.value
              contextWindow = parsedWindow.value
              contextAt = parsedContextAt.value
              contextAtDisplay = parsedContextAt.display
            }

            const { targetKey, verdictKind } = classifyRole(rawRole)
            const profile = resolveProfile(model)

            let window: number | null = null
            let windowSource = "not known"
            if (windowOverride !== null) {
              window = windowOverride
              windowSource = "window_override(arg)"
            } else if (contextWindow !== null) {
              window = contextWindow
              windowSource = roomWindowSource
            }

            let threshold: number | null = null
            let thresholdSource = "not known"
            if (thresholdArg !== null) {
              threshold = thresholdArg
              thresholdSource = "threshold(arg)"
            } else if (storedTarget !== null) {
              threshold = storedTarget
              thresholdSource = "room.session(context_target)"
            } else if (profile !== null && targetKey !== null) {
              const tokenTargetKey =
                targetKey === "handoff" ? "handoff_tokens" : targetKey === "land_by" ? "land_by_tokens" : null
              const tokenTarget = tokenTargetKey ? validPositiveNumber(profile[tokenTargetKey]) : null
              if (tokenTarget !== null) {
                if (window !== null) {
                  const derived = validFraction(tokenTarget / window)
                  if (derived !== null) {
                    threshold = derived
                    thresholdSource = `model profile '${profile.name}' — ${targetKey} = ${n(tokenTarget)} tokens of the ${n(window)} window`
                  }
                }
              } else {
                const frac = validFraction(profile[targetKey])
                if (frac !== null) {
                  threshold = frac
                  thresholdSource = `model profile '${profile.name}' — ${targetKey}`
                }
              }
            }

            let pct: number | null = null
            let thresholdTokens: number | null = null
            let remainingTokens: number | null = null
            let headroomToThresholdTokens: number | null = null
            let overThreshold: boolean | null = null
            const missing: string[] = []
            let verdict: string

            if (contextTokens !== null && window !== null && threshold !== null) {
              pct = contextTokens / window
              remainingTokens = Math.max(0, window - contextTokens)
              thresholdTokens = Math.round(window * threshold)
              headroomToThresholdTokens = Math.max(0, thresholdTokens - contextTokens)
              overThreshold = pct >= threshold
              const overBy = `${(pct * 100).toFixed(1)}% ≥ ${(threshold * 100).toFixed(0)}% target (${n(thresholdTokens)} tokens), over by ${n(contextTokens - thresholdTokens)} tokens`
              if (overThreshold) {
                if (verdictKind === "LAND") {
                  verdict = `LAND: at ${overBy}. Take on no new work (no new file, finding, section or search). Finish the thing you are on (going over to do that is fine), then write your output, or a PARTIAL (what is done · what remains · where you stopped) where your dispatch says.`
                } else if (verdictKind === "HANDOFF") {
                  if (rawRole?.toLowerCase() === "standing") {
                    verdict = `HANDOFF: at ${overBy}. Finish the current step (going over to do that is fine), then hand over your standing seat (oc.sh standing hand-over <role> --carry FILE) and end your turn.`
                  } else {
                    verdict = `HANDOFF: at ${overBy}. Finish the current step (going over to do that is fine), then write state/baton (ConductorState + Anchor Points) and continue in a fresh session.`
                  }
                } else {
                  verdict = `TARGET REACHED: at ${overBy}. Role is not known (no LAND vs HANDOFF classification assumed).`
                }
              } else {
                verdict = `OK: ${(pct * 100).toFixed(1)}% of the true window, ${n(headroomToThresholdTokens)} tokens of headroom to your ${(threshold * 100).toFixed(0)}% target (${n(thresholdTokens)} tokens); ${n(remainingTokens)} to window end (${n(window)}).`
              }
            } else {
              if (liveMissingReason !== null) missing.push(liveMissingReason)
              if (contextTokens === null) missing.push("context_tokens not known")
              if (window === null) missing.push("context_window not known")
              if (threshold === null) {
                if (rawRole === null) {
                  missing.push("role not known")
                } else if (targetKey === null) {
                  missing.push(`role '${rawRole}' not recognized`)
                }
                if (model === null) {
                  missing.push("model not known")
                } else if (profile === null) {
                  missing.push(`no exact context profile for model '${model}'`)
                }
                missing.push("target not known")
              }
              verdict = `NOT KNOWN: ${missing.join("; ")}`
            }

            const lines = [
              `CONTEXT STATUS — session ${sessionID}`,
              `current time: ${clock.local} (${clock.timezone}) · UTC: ${clock.utc}`,
              `engine: ${engine ?? "not known"} · role: ${rawRole ?? "not known"} · model: ${model ?? "not known"}`,
              `context occupancy (used): ${contextTokens !== null ? `${n(contextTokens)} tokens` : "not known"} · context_at: ${contextAtDisplay}`,
              `window: ${window !== null ? `${n(window)} — true window, no output reserve` : "not known"} · window source: ${windowSource}`,
              `model profile: ${profile ? profile.name : "not known"} · your target: ${threshold !== null ? `${(threshold * 100).toFixed(0)}%${thresholdTokens !== null ? ` (${n(thresholdTokens)} tokens)` : ""}` : "not known"} · source: ${thresholdSource}`,
              `occupancy: ${pct !== null ? `${(pct * 100).toFixed(1)}%` : "not known"}`,
              `verdict: ${verdict}`,
              lastTurnOutcomeLine ?? "",
              profile?.note ? `note: ${profile.note}` : "",
            ].filter(Boolean)

            return {
              content: lines.join("\n"),
              metadata: {
                ok: true,
                sessionID,
                clock,
                engine,
                role: rawRole,
                model,
                contextTokens,
                contextWindow,
                contextAt,
                window,
                windowSource,
                profile: profile
                  ? {
                      name: profile.name,
                      conductor: validFraction(profile.conductor),
                      handoff: validFraction(profile.handoff),
                      land_by: validFraction(profile.land_by),
                      handoff_tokens: validPositiveNumber(profile.handoff_tokens),
                      land_by_tokens: validPositiveNumber(profile.land_by_tokens),
                    }
                  : null,
                threshold,
                thresholdSource,
                thresholdTokens,
                percentUsed: pct !== null ? Number(pct.toFixed(4)) : null,
                overThreshold,
                remainingTokens,
                headroomToThresholdTokens,
                lastTurnOutcome,
                missing,
              },
            }
          })
        },
      })
    })
  })
}

// @beacon[
//   id=auto-beacon@ContextStatusPlugin-sv9x,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Register advisory context_status over one oc.sh room session door: live OpenCode or stored other-engine window, never profile.window; target argument then stored target then exact-ids role policy. Report LAND/HANDOFF advice, clocks, failed turn outcome and unknown facts; only door/argument errors refuse, not context fill.,
// ]
const ContextStatusPlugin = {
  id: "opencode-companion.context-status",
  effect(ctx: any) {
    return setupContextStatus(ctx)
  },
}

export default ContextStatusPlugin
