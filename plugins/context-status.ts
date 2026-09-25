/**
 * context-status.ts — OpenCode plugin: the `context_status` tool.
 *
 * Gives agents MEASURED context-window self-knowledge (the D2 item, [ap:IA0TO3] /
 * [ap:EZ6JGQ]): tokens used, effective window, percent occupied, remaining headroom,
 * and a verdict against a threshold that depends on the MODEL and on the ROLE:
 *   - conductor / primary session  → the model's `handoff` fraction   (HANDOFF verdict)
 *   - worker (a child session, or a session whose metadata.kind is seat | helper — oc_seat.py)
 *                                  → the model's `land_by` fraction   (LAND verdict)
 * The per-model fractions live in CONTEXT_PROFILES below — the ONE machine-readable
 * home of them (Dan's ruling, Manager-Session-036, [ap:8U53VS]). The cast page
 * [ap:DDXU5A] mirrors this table; edit here first.
 *
 * Data sources (all server-side, zero cache impact — this is an on-demand tool):
 *   - client.session.messages → last assistant message tokens (same basis OpenCode's
 *     own overflow/compaction math uses: tokens.total || input+output+cache.read+cache.write)
 *   - client.session.get      → session cumulative tokens + cost + model
 *   - client.config.providers → the model catalog's limit.context / limit.output
 *     (the same data behind the TUI's /context). Falls back to the 1M regime default
 *     from AGENTS.md when lookup fails; window_override arg always wins.
 *
 * Install: referenced as "./plugins/context-status.ts" in ~/.config/opencode/opencode.json
 * plugin[] (file plugins resolve relative to the config file). Loads at server boot.
 */
import { tool, type Plugin } from "@opencode-ai/plugin"

const REGIME_DEFAULT_WINDOW = 1_000_000 // fallback only, used when the catalog lookup fails

/**
 * Per-model context profiles — fractions of the TRUE (catalog) window.
 *   handoff: where a conductor / primary session stops dispatching and hands off.
 *   land_by: where a worker stops taking on new work and lands (output or PARTIAL).
 * Why they differ by model: the 0.55 handoff is a DEGRADATION line for ~1M models.
 * xAI caps Grok 4.x at 500K precisely where it is still reliable, so Grok runs close to
 * its window; 0.90 leaves ~50K to write the state/handoff/report after the line.
 * First match wins; the last entry is the default. Ruled by Dan, Manager-Session-036.
 */
const CONTEXT_PROFILES: Array<{ name: string; match: RegExp; handoff: number; land_by: number }> = [
  { name: "grok-4.x (window already cut at the reliable point)", match: /grok-4/i, handoff: 0.9, land_by: 0.9 },
  { name: "default (~1M cast)", match: /.*/, handoff: 0.55, land_by: 0.65 },
]

// @beacon[
//   id=auto-beacon@resolveProfile-uyqa,
//   role=resolveProfile,
//   slice_labels=opc-basic,
//   kind=ast,
// ]
function resolveProfile(modelID: string) {
  return CONTEXT_PROFILES.find((p) => p.match.test(modelID)) ?? CONTEXT_PROFILES[CONTEXT_PROFILES.length - 1]
}

interface TokenBlob {
  total?: number
  input?: number
  output?: number
  reasoning?: number
  cache?: { read?: number; write?: number }
}

function sumTokens(t: TokenBlob | undefined | null): number {
  if (!t) return 0
  if (typeof t.total === "number" && t.total > 0) return t.total
  return (t.input ?? 0) + (t.output ?? 0) + (t.cache?.read ?? 0) + (t.cache?.write ?? 0)
}

/** Recursively hunt the providers payload for a model entry matching providerID+modelID. */
function findModelLimit(node: unknown, providerID: string, modelID: string, depth = 0): { context?: number; output?: number } | null {
  if (!node || depth > 8) return null
  if (Array.isArray(node)) {
    for (const item of node) {
      const hit = findModelLimit(item, providerID, modelID, depth + 1)
      if (hit) return hit
    }
    return null
  }
  if (typeof node === "object") {
    const rec = node as Record<string, unknown>
    // Candidate shapes: {id: modelID, limit:{context,output}} under a provider node,
    // or a map keyed by model id: { "qwen/qwen3.8-max-0902": {limit:{...}} }
    const keyed = rec[modelID] as Record<string, unknown> | undefined
    if (keyed && typeof keyed === "object" && keyed.limit && typeof keyed.limit === "object") {
      const lim = keyed.limit as Record<string, unknown>
      return { context: Number(lim.context) || undefined, output: Number(lim.output) || undefined }
    }
    const idMatches = rec.id === modelID || rec.modelID === modelID || rec.slug === modelID
    if (idMatches && rec.limit && typeof rec.limit === "object") {
      const lim = rec.limit as Record<string, unknown>
      return { context: Number(lim.context) || undefined, output: Number(lim.output) || undefined }
    }
    for (const v of Object.values(rec)) {
      const hit = findModelLimit(v, providerID, modelID, depth + 1)
      if (hit) return hit
    }
  }
  return null
}

// @beacon[
//   id=auto-beacon@ContextStatusPlugin-sv9x,
//   role=ContextStatusPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
// ]
export const ContextStatusPlugin: Plugin = async ({ client }) => {
  return {
    tool: {
      context_status: tool({
        description:
          "Report THIS session's live context-window occupancy from the server's own accounting (measured, not estimated): tokens used, the true context window, percent used, headroom remaining, cost so far, and a verdict against YOUR threshold — which depends on your model and role: a conductor/primary session is judged against the model's handoff fraction (0.55 on the ~1M cast, 0.90 on Grok 4.x), a worker against the model's land_by fraction (0.65 on the ~1M cast, 0.90 on Grok 4.x). Call it before deciding on large loads, at handoff/baton decision points, and whenever doctrine asks 'how full am I'. A human-directed full load that stays under the threshold is pre-authorized — do not refuse it.",
        args: {
          threshold: tool.schema.number().optional().describe("Explicit threshold as a fraction of the true window; overrides the model profile. A worker passes its dispatch's context_regime.land_by; a conductor passes StageConfiguration's context_handoff_threshold only when that is a number rather than 'model'."),
          window_override: tool.schema.number().optional().describe("Explicit context window in tokens; overrides the catalog lookup (use when the true window for your model is stated in your dispatch/StageConfiguration)."),
        },
        async execute(args, ctx) {
          const warnings: string[] = []

          // 1. Session record (cumulative totals, cost, session model)
          let session: Record<string, unknown> | null = null
          try {
            const r: any = await client.session.get({ path: { id: ctx.sessionID } })
            session = (r?.data ?? r) as Record<string, unknown>
          } catch (e: any) {
            warnings.push(`session.get failed: ${e?.message ?? e}`)
          }

          // 2. Last assistant message tokens (the occupancy basis, matching overflow.ts)
          let last: Record<string, unknown> | null = null
          try {
            const r: any = await client.session.messages({ path: { id: ctx.sessionID } })
            const msgs = (r?.data ?? r) as Array<{ info?: Record<string, unknown> }>
            if (Array.isArray(msgs)) {
              for (let i = msgs.length - 1; i >= 0; i--) {
                const info = msgs[i]?.info
                // Skip the in-flight assistant message (tokens not finalized yet — all zeros).
                if (info && info.role === "assistant" && info.tokens && sumTokens(info.tokens as TokenBlob) > 0) {
                  last = info
                  break
                }
              }
            }
          } catch (e: any) {
            warnings.push(`session.messages failed: ${e?.message ?? e}`)
          }

          const usedTokens = sumTokens((last?.tokens as TokenBlob) ?? undefined)
          const providerID = String(last?.providerID ?? (session?.model as any)?.providerID ?? "")
          const modelID = String(last?.modelID ?? (session?.model as any)?.modelID ?? "")

          // Role: a child session (parentID set) is a dispatched worker; otherwise conductor/primary.
          // A seat (a top-level fork that fills a conductor's socket) or a helper is a worker too: oc_seat.py
          // stamps metadata.kind on it (Manager-Session-058).
          const seatKind = String((session?.metadata as any)?.kind ?? "")
          const isWorker = Boolean(session?.parentID) || seatKind === "seat" || seatKind === "helper"
          const role = isWorker ? "worker" : "conductor/primary"
          const profile = resolveProfile(modelID)
          const explicit = typeof args.threshold === "number" && args.threshold > 0 && args.threshold <= 1
          const threshold = explicit ? (args.threshold as number) : isWorker ? profile.land_by : profile.handoff
          const thresholdSource = explicit
            ? "threshold(arg)"
            : `model profile '${profile.name}' — ${isWorker ? "land_by" : "handoff"}`

          // 3. Window: override > catalog > regime default
          let window = 0
          let outputLimit = 0
          let windowSource = "unavailable"
          if (typeof args.window_override === "number" && args.window_override > 0) {
            window = args.window_override
            windowSource = "window_override(arg)"
          } else if (modelID) {
            try {
              const r: any = await client.config.providers()
              const payload = r?.data ?? r
              const hit = findModelLimit(payload, providerID, modelID)
              if (hit?.context) {
                window = hit.context
                outputLimit = hit.output ?? 0
                windowSource = "catalog(models.dev via /config/providers)"
              }
            } catch (e: any) {
              warnings.push(`config.providers failed: ${e?.message ?? e}`)
            }
          }
          if (!window) {
            window = REGIME_DEFAULT_WINDOW
            windowSource = windowSource === "unavailable" ? "regime-default(1M, AGENTS.md)" : windowSource
            warnings.push(`catalog lookup unavailable for ${providerID}/${modelID}; using 1M regime default — pass window_override for precision`)
          }

          // 4. The window threshold arithmetic runs against: the TRUE window, with NO output reserve.
          //    Doctrine ([ap:EZ6JGQ]): "Do threshold arithmetic against your TRUE window".
          //    2026-09-21 (Manager-Session-028): this used to subtract the model's max-OUTPUT ceiling, on the
          //    catalog path only and never on the window_override path — so one session reported two different
          //    percentages depending on an optional argument. On DeepSeek V4.1 Flash (1,048,576 ctx, 384,000 max
          //    output) the 0.55 line landed at 365,517 instead of 576,717, and a conductor handed off while
          //    still holding ~208K of real headroom. The ceiling is informational only; never subtract it here.
          const effectiveWindow = Math.max(1, window)
          const pct = usedTokens / effectiveWindow
          const remaining = Math.max(0, effectiveWindow - usedTokens)
          const thresholdTokens = Math.round(effectiveWindow * threshold)
          const headroomToThreshold = Math.max(0, thresholdTokens - usedTokens)
          const overThreshold = pct >= threshold
          const overBy = `${(pct * 100).toFixed(1)}% ≥ ${(threshold * 100).toFixed(0)}% threshold (${thresholdTokens.toLocaleString("en-US")} tokens) — over by ${(usedTokens - thresholdTokens).toLocaleString("en-US")} tokens`
          const verdict = overThreshold
            ? isWorker
              ? `LAND: at ${overBy}. Stop taking on new work now — no new file, finding, section or search. Finish the unit you are on and write your output, or a PARTIAL (what is done · what remains · where you stopped) where your dispatch says.`
              : `HANDOFF: at ${overBy}. Finish the current step, write state/baton (ConductorState + Anchor Points), and continue in a fresh session.`
            : `OK: ${(pct * 100).toFixed(1)}% of the true window — ${headroomToThreshold.toLocaleString("en-US")} tokens of headroom to the ${(threshold * 100).toFixed(0)}% threshold (${thresholdTokens.toLocaleString("en-US")} tokens); ${remaining.toLocaleString("en-US")} to window end (${effectiveWindow.toLocaleString("en-US")}).`

          const cumTokens = (session?.tokens as TokenBlob) ?? undefined
          const cost = typeof session?.cost === "number" ? session.cost : undefined

          const lines = [
            `CONTEXT STATUS — session ${ctx.sessionID} (agent: ${ctx.agent})`,
            `model: ${providerID || "?"}/${modelID || "?"} · window source: ${windowSource}`,
            `context occupancy (used): ${usedTokens.toLocaleString("en-US")} tokens`,
            `window: ${effectiveWindow.toLocaleString("en-US")} — true window, no output reserve applied${outputLimit ? ` (model output ceiling ${outputLimit.toLocaleString("en-US")}, informational only)` : ""}`,
            `role: ${role} · model profile: ${profile.name} (handoff ${(profile.handoff * 100).toFixed(0)}% · land_by ${(profile.land_by * 100).toFixed(0)}%)`,
            `occupancy: ${(pct * 100).toFixed(1)}% · threshold: ${(threshold * 100).toFixed(0)}% (${thresholdTokens.toLocaleString("en-US")} tokens) · source: ${thresholdSource}`,
            `verdict: ${verdict}`,
            cumTokens ? `session cumulative: in=${cumTokens.input ?? 0} out=${cumTokens.output ?? 0} reasoning=${cumTokens.reasoning ?? 0} cache.read=${cumTokens.cache?.read ?? 0} cache.write=${cumTokens.cache?.write ?? 0}${cost !== undefined ? ` · cost=$${cost.toFixed(4)}` : ""}` : "",
            warnings.length ? `warnings: ${warnings.join(" | ")}` : "",
          ].filter(Boolean)

          return {
            output: lines.join("\n"),
            metadata: {
              sessionID: ctx.sessionID,
              agent: ctx.agent,
              providerID,
              modelID,
              window,
              outputLimit,
              effectiveWindow,
              windowSource,
              usedTokens,
              percentUsed: Number(pct.toFixed(4)),
              role,
              profile: { name: profile.name, handoff: profile.handoff, land_by: profile.land_by },
              threshold,
              thresholdSource,
              thresholdTokens,
              overThreshold,
              remainingTokens: remaining,
              headroomToThresholdTokens: headroomToThreshold,
              sessionCumulativeTokens: cumTokens ?? null,
              sessionCost: cost ?? null,
              warnings,
            },
          }
        },
      }),
    },
  }
}

export default ContextStatusPlugin
