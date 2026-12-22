/**
 * index.ts — Effect-native OpenCode v2.5.1 directory plugin package entry for opencode-companion.
 *
 * Exports `{ id: "opencode-companion.bundle", effect(ctx) }` and ONE shared Effect-native
 * process-group child runner (`runScopedJSON`) with zero local deadlines and an uninterruptible
 * `-pgid` `SIGKILL` + reap finalizer on fiber interruption, sibling failure, or Location unload.
 *
 * Registers Effect-native child plugins directly on `ctx`, composes non-spawning Promise plugins
 * (including untouched `context-status.ts`) under the same plugin `Scope` via `fromPromise`,
 * and registers `opencode-companion.source/status` RPC only after every child plugin succeeds.
 */
import { spawn, type SpawnOptions } from "node:child_process"
import { Effect } from "effect"
import { fromPromise } from "@opencode/plugin/promise/adapter"
import AnthropicCacheRolePlugin from "./anthropic-cache-role.ts"
import CommandMemoryCapPlugin from "./command-memory-cap.ts"
import ContextStatusPlugin from "./context-status.ts"
import DeleteGuardPlugin from "./delete-guard.ts"
import McpFetchTimeoutPlugin from "./mcp-fetch-timeout.ts"
import OpenAIUsageTapPlugin, { getObserverSource } from "./openai-usage-tap.ts"
import ReadableProsePlugin from "./readable-prose.ts"
import RelayLegGuardPlugin from "./relay-leg-guard.ts"
import RunOnSafeguardPlugin from "./runon-safeguard.ts"
import ToolOutputStubPlugin from "./tool-output-stub.ts"
import TurnFailureNoticePlugin, { getTurnFailureObserverStatus } from "./turn-failure-notice.ts"
import { pluginDir, sourceIdentity } from "./source-context.ts"

const CHILD_PLUGINS = [
  AnthropicCacheRolePlugin,
  CommandMemoryCapPlugin,
  ContextStatusPlugin,
  DeleteGuardPlugin,
  McpFetchTimeoutPlugin,
  OpenAIUsageTapPlugin,
  ReadableProsePlugin,
  RelayLegGuardPlugin,
  RunOnSafeguardPlugin,
  ToolOutputStubPlugin,
  TurnFailureNoticePlugin,
] as const

export const COMPANION_PLUGIN_IDS = CHILD_PLUGINS.map((child) => child.id)

export const SOURCE_RPC = {
  id: "opencode-companion.source",
  methods: {
    status: {
      input: {},
      output: { type: "object", additionalProperties: true },
    },
  },
  events: {},
} as const

export const SESSION_IDENTITY_ENV_VARS = [
  "CC_CONTEXT_EXECUTION_ID",
  "CC_CONTEXT_GENERATION",
  "CC_CONTEXT_BINDING",
  "AGY_CONTEXT_EXECUTION_ID",
  "AGY_CONTEXT_GENERATION",
  "AGY_CONTEXT_BINDING",
  "OPENCODE_SESSION_ID",
] as const

/**
 * Build a clean single-identity child environment for OpenCode hook subprocesses (O21, Desk D-899 rev 1).
 *
 * Strips every Claude, Neon, and inherited OpenCode session-identity variable so I-3
 * (`engine.identity.session_identity`) never sees `several_identities` or a stale ambient ID,
 * and sets `OPENCODE_SESSION_ID` strictly from a non-empty hooked `event.sessionID`.
 *
 * Tolerated (Design §6.5 same-user limit, Desk D-899 rev 1): deliberate same-user forging of
 * `OPENCODE_SESSION_ID` in a process environment stays outside the same-user trust boundary.
 */
export function opencodeSessionEnv(
  sessionID: unknown,
  baseEnv: NodeJS.ProcessEnv = process.env,
): NodeJS.ProcessEnv {
  const childEnv: NodeJS.ProcessEnv = { ...baseEnv }
  for (const name of SESSION_IDENTITY_ENV_VARS) {
    delete childEnv[name]
  }
  if (typeof sessionID === "string" && sessionID.trim()) {
    childEnv.OPENCODE_SESSION_ID = sessionID.trim()
  }
  return childEnv
}

// @beacon[
//   id=opc-plugin@runScopedJSON,
//   slice_labels=opc-opencode-sessions,opc-proxy-plugins,opc-runtime-code,
//   kind=ast,
//   comment=Shared Effect-native process-group child JSON runner built on Effect.scoped and Effect.acquireRelease: spawns detached:true with optional explicit env forwarding (used with opencodeSessionEnv for locked O21 single-identity OPENCODE_SESSION_ID forwarding) and zero local child.kill() deadlines, sends SIGKILL to -pgid and awaits reap inside an uninterruptible finalizer on fiber interruption or scope close, and fails visibly on non-zero exit or invalid JSON.,
// ]
export function runScopedJSON(
  command: string,
  args: readonly string[],
  stdinPayload?: unknown,
  env?: NodeJS.ProcessEnv,
): Effect.Effect<any, Error> {
  return Effect.scoped(
    Effect.gen(function* () {
      const handle = yield* Effect.acquireRelease(
        Effect.sync(() => {
          const spawnOptions: SpawnOptions = {
            detached: true,
            stdio: [stdinPayload !== undefined ? "pipe" : "ignore", "pipe", "pipe"],
          }
          if (env !== undefined) {
            spawnOptions.env = env
          }
          const child = spawn(command, [...args], spawnOptions)
          let stdout = ""
          let stderr = ""
          let closed = false
          let outcome: { ok: true; value: any } | { ok: false; error: Error } | undefined
          let resumeOutcome: ((eff: Effect.Effect<any, Error>) => void) | undefined
          const closeWaiters: Array<() => void> = []

          const settle = (result: { ok: true; value: any } | { ok: false; error: Error }) => {
            if (outcome !== undefined) return
            outcome = result
            const cb = resumeOutcome
            resumeOutcome = undefined
            if (cb) cb(result.ok ? Effect.succeed(result.value) : Effect.fail(result.error))
          }

          const markClosed = () => {
            if (closed) return
            closed = true
            for (const wake of closeWaiters.splice(0)) wake()
          }

          child.stdout?.setEncoding("utf8").on("data", (chunk: string) => {
            stdout += chunk
          })
          child.stderr?.setEncoding("utf8").on("data", (chunk: string) => {
            stderr += chunk
          })
          child.once("error", (err: Error) => {
            markClosed()
            settle({ ok: false, error: new Error(`${command} failed to spawn: ${err.message}`) })
          })
          child.once("close", (code: number | null, signal: NodeJS.Signals | null) => {
            markClosed()
            if (code !== 0) {
              const detail = stderr.trim() || (signal ? `terminated by signal ${signal}` : `exited ${code}`)
              settle({ ok: false, error: new Error(`${command} failed: ${detail}`) })
              return
            }
            const trimmed = stdout.trim()
            if (!trimmed) {
              settle({ ok: false, error: new Error(`${command} returned empty stdout (expected JSON)`) })
              return
            }
            try {
              settle({ ok: true, value: JSON.parse(trimmed) })
            } catch (err: any) {
              settle({ ok: false, error: new Error(`${command} returned invalid JSON: ${err?.message ?? err}`) })
            }
          })
          if (stdinPayload !== undefined && child.stdin) {
            child.stdin.on("error", (err: any) => {
              if (err?.code !== "EPIPE") {
                settle({ ok: false, error: new Error(`${command} stdin write failed: ${err?.message ?? err}`) })
              }
            })
            child.stdin.end(JSON.stringify(stdinPayload))
          }

          return {
            child,
            isClosed: () => closed,
            awaitResult: () =>
              Effect.callback<any, Error>((resume) => {
                if (outcome !== undefined) {
                  resume(outcome.ok ? Effect.succeed(outcome.value) : Effect.fail(outcome.error))
                  return
                }
                resumeOutcome = resume
              }),
            awaitClose: () =>
              closed
                ? Effect.void
                : Effect.callback<void>((resume) => {
                    if (closed) {
                      resume(Effect.void)
                      return
                    }
                    closeWaiters.push(() => resume(Effect.void))
                  }),
          }
        }),
        (proc) =>
          Effect.uninterruptible(
            Effect.gen(function* () {
              if (proc.isClosed()) return
              const pid = proc.child.pid
              if (typeof pid === "number" && pid > 0) {
                try {
                  process.kill(-pid, "SIGKILL")
                } catch (err: any) {
                  if (err?.code !== "ESRCH") {
                    try {
                      proc.child.kill("SIGKILL")
                    } catch (inner: any) {
                      if (inner?.code !== "ESRCH") {
                        console.warn(`runScopedJSON: failed to SIGKILL -${pid}: ${inner?.message ?? inner}`)
                      }
                    }
                  }
                }
              }
              yield* proc.awaitClose()
            }),
          ),
      )
      return yield* handle.awaitResult()
    }),
  )
}

function registerChild(child: any, ctx: any): Effect.Effect<void, any, any> {
  if (typeof child.effect === "function") return child.effect(ctx)
  if (typeof child.setup === "function") return fromPromise(child).effect(ctx)
  return Effect.fail(new Error(`Companion plugin ${child?.id ?? "<unknown>"} exports neither effect(ctx) nor setup(ctx)`))
}

// @beacon[
//   id=opc-plugin@CompanionPluginBundle,
//   slice_labels=opc-runtime-code,opc-proxy-plugins,opc-opencode-sessions,
//   kind=ast,
//   comment=Effect-native OpenCode v2.5.1 directory plugin bundle ({ id, effect(ctx) }) exporting shared runScopedJSON (-pgid SIGKILL + reap interruption finalizer), registering all eleven active companion plugins (including turn-failure-notice) under one plugin Scope, and exposing opencode-companion.source/status RPC projecting turn_failure_observer alongside openai_observer.,
// ]
const CompanionPluginBundle = {
  id: "opencode-companion.bundle",
  effect(ctx: any) {
    return Effect.gen(function* () {
      const loadedAtMs = Date.now()
      const activeIds: string[] = []
      for (const child of CHILD_PLUGINS) {
        yield* registerChild(child, ctx)
        activeIds.push(child.id)
      }
      yield* ctx.rpc.register(SOURCE_RPC, {
        status: () =>
          Effect.sync(() => ({
            schema: 1,
            companion_source: sourceIdentity(),
            plugin_dir: pluginDir(),
            plugins: [...activeIds],
            loaded_at_ms: loadedAtMs,
            pid: process.pid,
            openai_observer: getObserverSource(),
            turn_failure_observer: getTurnFailureObserverStatus(),
          })),
      })
    })
  },
}

export default CompanionPluginBundle
