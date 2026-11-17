/** The opt-in C2 guard for relay implementation legs, never the relay's auditors. */

type RecordValue = Record<string, any>
export type RelayScope =
  | { status: "inside"; sessionID: string; legID: string; lineage: string[]; leg: RecordValue; session: RecordValue }
  | { status: "outside" | "unknown" }

const LEG_ROWS = new Set(["IMPL.primary", "IMPL.step_up"])
const AUDIT_ROWS = new Set(["AUDIT_IMPL.findings", "AUDIT_IMPL.adjudicator"])
const record = (value: any): value is RecordValue => value !== null && typeof value === "object" && !Array.isArray(value)
const unwrap = (value: any) => record(value) && "data" in value ? value.data : value

/** The launch metadata is the only scope authority; a failed read never scopes a session in. */
export async function relayScope(ctx: any, sessionID: unknown): Promise<RelayScope> {
  if (typeof sessionID !== "string" || !sessionID.startsWith("ses_")) return { status: "outside" }
  const seen = new Set<string>(), lineage: string[] = []
  let current = sessionID, own: RecordValue | undefined
  try {
    while (current.startsWith("ses_") && !seen.has(current)) {
      seen.add(current)
      lineage.push(current)
      const session = unwrap(await ctx.session.get({ sessionID: current }))
      if (!record(session) || session.id !== current) return { status: "unknown" }
      if (!own) own = session
      if (session.metadata !== undefined && !record(session.metadata)) return { status: "unknown" }
      const metadata = session.metadata ?? {}
      if (metadata.launcher === "oc_relay" && AUDIT_ROWS.has(metadata.row)) return { status: "outside" }
      if (metadata.launcher === "oc_relay" && LEG_ROWS.has(metadata.row)) {
        return { status: "inside", sessionID, legID: current, lineage, leg: session, session: own }
      }
      if (typeof metadata.parent_seat !== "string" || !metadata.parent_seat) return { status: "outside" }
      if (metadata.parent_seat.startsWith("cc-")) return { status: "outside" }
      current = metadata.parent_seat
    }
    return { status: "unknown" }
  } catch {
    return { status: "unknown" }
  }
}

// @beacon[
//   id=relay-leg-guard@setupRelayLegGuard,
//   slice_labels=opc-relay-series,
//   kind=ast,
//   comment=Reads the flat launch metadata and parent chain from a shell tool hook with relay audit rows excluded and unavailable metadata left unguarded.,
// ]
export async function setupRelayLegGuard(ctx: any): Promise<void> {
  await ctx.tool.hook("execute.before", async (event: any) => {
    if (event?.tool !== "shell") return
    await relayScope(ctx, event.sessionID)
  })
}

const RelayLegGuardPlugin = { id: "opencode-companion.relay-leg-guard", setup: setupRelayLegGuard }
export default RelayLegGuardPlugin
