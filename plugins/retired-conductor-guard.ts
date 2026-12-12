/**
 * retired-conductor-guard.ts — the OpenCode side of the retired-Conductor fence (W1-F2 C22).
 *
 * A session whose birth metadata says `lifetime_class: "conductor"` with a bound `program` is a
 * Conductor (or its fork). Once a successor holds that program, or the program is sealed, the
 * Conductor may still read the tree but must not mutate it. On every mutating Workflowy call this
 * guard asks the one authority, `Room.holds`, through the house launcher
 * (`bash <root>/scripts/oc.sh room holds program:[ap:P] --session <sid> --index-only --json`, 5 s
 * bound): only `ok === true` AND `data.ok === true` lets the call through. A definitive
 * `data.ok === false` carries the Room's canonical refusal ("You are retired: Conductor -NNN holds
 * [ap:P]; end your turn."), and an unreadable engine or launcher fails closed with the
 * cannot-verify text. There is no bun:sqlite, no duplicated SQL, no cached verdict and no network.
 *
 * Read-only verbs, every read-only tool family (beacon, glimpse, slice_group, system …) and every
 * other role are untouched: nothing is spawned for them. A guard failure never breaks a step.
 */
import { spawn } from "node:child_process"
import { stableEntry } from "./source-context.ts"
import { loadSessionMetadataSchema } from "./companion-schema.ts"

type RecordValue = Record<string, any>
const record = (value: any): value is RecordValue =>
  value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => (record(value) && "data" in value ? value.data : value)

function buildMutatingVerbs(raw: Record<string, string[]>): Record<string, Set<string>> {
  const out: Record<string, Set<string>> = {}
  for (const [family, verbs] of Object.entries(raw)) out[family] = new Set(verbs)
  return out
}

const SESSION_SCHEMA = loadSessionMetadataSchema()
/** The closed mutating Workflowy verb set loaded from config/session_metadata.schema.json. */
export const MUTATING_VERBS: Record<string, Set<string>> = buildMutatingVerbs(SESSION_SCHEMA.retired_conductor_mutating_verbs);
export const HOLD_DEADLINE_MS = 5_000
const WORKFLOWY_PREFIX = "workflowy_"
const PROGRAM_PATTERN = new RegExp(SESSION_SCHEMA.program_handle_pattern)

/** The fail-closed answer: an unreadable hold never reads as permission. */
export function failClosed(program: string, why: string): string {
  return `Cannot verify Conductor hold for ${program}: ${why}; refusing write.`
}

/** (family, verb) for one workflowy_* call whose verb is in the closed mutating set, else null. */
export function mutatingVerb(tool: unknown, input: unknown): { family: string; verb: string } | null {
  if (typeof tool !== "string" || !tool.startsWith(WORKFLOWY_PREFIX)) return null
  const family = tool.slice(WORKFLOWY_PREFIX.length)
  const verb = record(input) && typeof input.verb === "string" ? input.verb.trim() : ""
  return MUTATING_VERBS[family]?.has(verb) ? { family, verb } : null
}

/** The bound program when this birth metadata is a Conductor's, else null (forks carry the same class). */
export function conductorProgram(metadata: unknown): string | null {
  if (!record(metadata) || metadata.lifetime_class !== "conductor") return null
  const program = typeof metadata.program === "string" ? metadata.program.trim() : ""
  return PROGRAM_PATTERN.test(program) ? program : null
}

/** The exact launcher argument tail: the one Room.holds question, index-only and JSON. */
export function holdCommand(program: string, session: string): string[] {
  return ["room", "holds", `program:${program}`, "--session", session, "--index-only", "--json"]
}

/** Run one command to completion within `timeout`, resolving with its parsed JSON stdout. */
export function processJSON(command: string, args: string[], timeout: number): Promise<any> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"] })
    let output = ""
    let error = ""
    const timer = setTimeout(() => {
      child.kill()
      reject(new Error(`the hold check exceeded its ${Math.round(timeout / 1000)} s deadline`))
    }, timeout)
    child.stdout.setEncoding("utf8").on("data", (text: string) => { output += text })
    child.stderr.setEncoding("utf8").on("data", (text: string) => { error += text })
    child.on("error", (failure: Error) => { clearTimeout(timer); reject(failure) })
    child.on("close", (code: number | null) => {
      clearTimeout(timer)
      if (code !== 0) { reject(new Error(error.trim() || `the hold launcher exited ${code}`)); return }
      try { resolve(JSON.parse(output)) } catch (failure) { reject(failure as Error) }
    })
  })
}

/** The one Room.holds question through the house launcher (never bare python, never SQL here). */
export async function launcherHold(program: string, session: string, options: any = {}): Promise<any> {
  const ocSh = options.ocSh ?? stableEntry("scripts/oc.sh")
  const run = options.run ?? processJSON
  return run("bash", [ocSh, ...holdCommand(program, session)], options.deadlineMs ?? HOLD_DEADLINE_MS)
}

/** One Room.holds answer as a refusal: null only while both `ok`s are true. */
export function holdRefusal(answer: any, program: string): string | null {
  const data = record(answer) && record(answer.data) ? answer.data : {}
  if (record(answer) && answer.ok === true && data.ok === true) return null
  if (data.ok === false && typeof data.refusal === "string" && data.refusal.trim()) return data.refusal.trim()
  const why = record(answer) && record(answer.error) && typeof answer.error.message === "string"
    ? answer.error.message
    : "the holder authority is unreadable"
  return failClosed(program, why)
}

// @beacon[
//   id=retired-conductor-guard@setupRetiredConductorGuard,
//   slice_labels=opc-runtime-code,opc-addressing,opc-proxy-plugins,
//   kind=ast,
//   comment=On every mutating Workflowy call from a Conductor birth, one index-only Room.holds through the oc.sh launcher decides: allow only when both the envelope and data.ok are true, otherwise deny through the permission hook with the Room's canonical refusal or the fail-closed cannot-verify text; the mutating verb set and program-handle pattern come from config/session_metadata.schema.json, and read-only verbs, read-only families and every other role spawn nothing.,
// ]
export async function setupRetiredConductorGuard(ctx: any, options: any = {}): Promise<() => void> {
  const refused = new Map<string, string>()
  const hold = options.hold ?? ((program: string, session: string) => launcherHold(program, session, options))
  const key = (session: unknown, call: unknown) => typeof session === "string" && typeof call === "string"
    ? JSON.stringify([session, call]) : null
  await ctx.tool.hook("execute.before", async (event: any) => {
    try {
      if (!record(event) || mutatingVerb(event.tool, event.input) === null) return
      const id = key(event.sessionID, event.id)
      if (id === null) return
      refused.delete(id)
      let metadata: any
      try { metadata = unwrap(await ctx.session.get({ sessionID: event.sessionID }))?.metadata } catch { return }
      const program = conductorProgram(metadata)
      if (!program) return
      let answer: any
      try {
        answer = await hold(program, event.sessionID)
      } catch (error: any) {
        refused.set(id, failClosed(program, error?.message ?? "the hold launcher failed"))
        return
      }
      const refusal = holdRefusal(answer, program)
      if (refusal) refused.set(id, refusal)
    } catch { /* A guard failure never becomes a refusal or a broken step. */ }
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

const RetiredConductorGuardPlugin = { id: "opencode-companion.retired-conductor-guard", setup: setupRetiredConductorGuard }
export default RetiredConductorGuardPlugin
