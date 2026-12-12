/**
 * billing-identity.ts — which saved login paid for each model call. Observation only.
 *
 * The ChatGPT plan (two accounts), Grok (subscription OAuth or metered key), OpenCode Go and
 * OpenRouter — every provider whose allocator row sets `billing_identity` (config/allocator-providers.json) —
 * bill whichever credential is ACTIVE for their integration when a step's model is
 * resolved; a switch reaches a running session at its next step, even inside a turn. OpenCode
 * keeps no credential on its messages, so each `model.request` on those providers reads the
 * integration's active connection (`ctx.integration.connection.active`: the same public,
 * secret-free record the model resolver reads moments earlier for this request) and appends one
 * line to ~/.local/state/opencode-companion/billing-identity/<UTC day>.jsonl.
 *
 * Only the connection type, credential ID and method are kept: never a credential value, the
 * connection's display label or an email. `oc.sh usage_db build` joins each line to its call (same
 * session, the latest line at or before the step's start and after the session's previous step;
 * OpenCode stamps a step's start after this hook, again on every retry) and maps the credential ID
 * to its subscription-registry label. A failed lookup or write records less; the request never
 * waits on the file and never fails because of this hook. The integration ID is the provider ID
 * for every provider the allocator marks this way (OpenCode's own fallback when a provider names no integration).
 */
import { appendFile, mkdir, readdir, unlink } from "node:fs/promises"
import { homedir } from "node:os"
import { join } from "node:path"
import { loadAllocatorProviders } from "./companion-schema.ts"

const KINDS = new Set(["primary", "compaction", "title", "generate"])
const METHODS = new Set(["key", "oauth", "external"])
const LOOKUP_MS = 2000
const KEEP_DAYS = 30
const ROOT = process.env.OC_BILLING_IDENTITY_ROOT || join(
  process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "opencode-companion", "billing-identity",
)
const DAY_FILE = /^(\d{4}-\d{2}-\d{2})\.jsonl$/

function scalarID(value: unknown): string | undefined {
  return typeof value === "string" && /^[\w.\-:/#+]{1,200}$/.test(value) ? value : undefined
}

function modelRef(model: any): string | undefined {
  return scalarID(model?.providerID) && scalarID(model?.id)
    ? `${model.providerID}/${model.id}${scalarID(model.variant) ? "#" + model.variant : ""}` : undefined
}

/** The connection's identity without its label, status message or any value. */
function connectionFacts(connection: any): Record<string, unknown> {
  if (connection === undefined || connection === null) return { connection: "none" }
  if (connection.type === "credential") {
    const id = typeof connection.id === "string" && /^[\w.\-]{1,128}$/.test(connection.id) ? connection.id : undefined
    if (!id) return { connection: "unusable" }
    return { connection: "credential", credential_id: id, ...(METHODS.has(connection.method) ? { method: connection.method } : {}) }
  }
  if (connection.type === "env")
    return { connection: "env", ...(typeof connection.name === "string" && /^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(connection.name)
      ? { env_name: connection.name } : {}) }
  return { connection: "unusable" }
}

const pending: { day: string, line: string }[] = []
let writing = false

function emit(row: Record<string, unknown>) {
  pending.push({ day: new Date(row.observed_at_ms as number).toISOString().slice(0, 10), line: JSON.stringify(row) })
  if (!writing) void drain()
}

async function drain() {
  writing = true
  try {
    while (pending.length) {
      const byDay = new Map<string, string[]>()
      for (const { day, line } of pending.splice(0)) {
        if (!byDay.has(day)) byDay.set(day, [])
        byDay.get(day)!.push(line)
      }
      await mkdir(ROOT, { recursive: true })
      for (const [day, lines] of byDay) await appendFile(join(ROOT, `${day}.jsonl`), lines.join("\n") + "\n")
    }
  } catch {
    // Observation only: these lines are lost and their calls stay unattributed; later lines still try.
    console.error(JSON.stringify({ source: "billing-identity", coverage_code: "billing_identity_write_failed" }))
  } finally {
    writing = false
    if (pending.length) void drain()
  }
}

/** Day files older than KEEP_DAYS; the usage database joins a line within minutes of its call. */
async function prune() {
  try {
    const cutoff = new Date(Date.now() - KEEP_DAYS * 86_400_000).toISOString().slice(0, 10)
    for (const name of await readdir(ROOT)) {
      const day = DAY_FILE.exec(name)?.[1]
      if (day && day < cutoff) await unlink(join(ROOT, name)).catch(() => {})
    }
  } catch { /* no folder yet, or unreadable: nothing to prune */ }
}

// @beacon[
//   id=billing-identity@BillingIdentityPlugin,
//   slice_labels=opc-basic,opc-proxy-plugins,opc-provider-billing,
//   kind=ast,
//   comment=Registers one model.request hook per provider in allocator_providers.billed_providers(); each reads the integration's active connection (public, secret-free) and appends session/provider/kind with credential ID and method to a per-day JSONL; usage_db build joins it to the call and the registry label. Never a value, label or email; never fails the request.,
// ]
const BillingIdentityPlugin = {
  id: "opencode-companion.billing-identity",
  async setup(ctx: any) {
    void prune()
    const providers = loadAllocatorProviders().billedProviders!()
    for (const providerID of providers) {
      await ctx.session.hook("model.request", async (event: any) => {
        try {
          // Taken before the lookup: the step's own start is stamped after this hook returns.
          const row: Record<string, unknown> = {
            schema: 1, observed_at_ms: Date.now(), session_id: scalarID(event?.sessionID), provider: providerID,
            model: modelRef(event?.model), kind: KINDS.has(event?.kind) ? event.kind : undefined,
            agent: scalarID(event?.agent), pid: process.pid,
          }
          let timer: ReturnType<typeof setTimeout> | undefined
          try {
            const connection = await Promise.race([
              ctx.integration.connection.active(providerID),
              new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("lookup timeout")), LOOKUP_MS) }),
            ])
            Object.assign(row, connectionFacts(connection))
          } catch {
            row.connection = "unavailable"
          } finally {
            clearTimeout(timer)
          }
          emit(row)
        } catch { /* the request never depends on this observation */ }
      }, { providerID })
    }
  },
}

export default BillingIdentityPlugin
