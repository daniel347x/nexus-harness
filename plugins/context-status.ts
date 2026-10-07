/**
 * context-status.ts — OpenCode plugin: the `context_status` tool.
 *
 * Gives agents MEASURED context-window self-knowledge (the D2 item, [ap:IA0TO3] / [ap:EZ6JGQ]):
 * tokens used, the true window, percent occupied, remaining headroom, and a verdict against a
 * threshold that depends on the MODEL and on the ROLE:
 *   - conductor / primary session → the model's `handoff` fraction (HANDOFF verdict)
 *   - worker (a child session, or a session whose metadata.kind is seat | helper — oc_seat.py)
 *                                 → the model's `land_by` fraction (LAND verdict)
 * The per-model fractions live in CONTEXT_PROFILES below, the ONE machine-readable home of them
 * (Dan's ruling, Manager-Session-036, [ap:8U53VS]). The cast page [ap:DDXU5A] mirrors this table;
 * edit here first.
 *
 * Data sources (server-side, on demand, no cache impact):
 *   - ctx.session.context → the messages since the last compaction; the newest finished assistant
 *     message's tokens are the occupancy, measured as OpenCode measures it for compaction
 *     (input + cache.read + cache.write + output + reasoning)
 *   - ctx.session.get     → cumulative tokens, cost, parentID, metadata
 *   - ctx.model.list      → the catalog limits: `limit.input` (the usable input budget, when the
 *     model has one smaller than its window) else `limit.context`. Falls back to the 1M regime
 *     default when the lookup fails; the window_override argument always wins.
 */

const REGIME_DEFAULT_WINDOW = 1_000_000 // fallback only, used when the catalog lookup fails

/**
 * Per-model context profiles — fractions of the TRUE window.
 *   handoff: where a conductor / primary session stops dispatching and hands off.
 *   land_by: where a worker stops taking on new work and lands (output or PARTIAL).
 * Why they differ by model: the 0.55 handoff is a DEGRADATION line for ~1M models. xAI caps
 * Grok 4.x at 500K precisely where it is still reliable, so Grok runs close to its window; 0.90
 * leaves ~50K to write the state/handoff/report after the line. First match wins; the last entry
 * is the default. Ruled by Dan, Manager-Session-036.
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

interface TokenUsage {
  input?: number
  output?: number
  reasoning?: number
  cache?: { read?: number; write?: number }
}

function occupancy(t: TokenUsage | undefined | null): number {
  if (!t) return 0
  return (t.input ?? 0) + (t.cache?.read ?? 0) + (t.cache?.write ?? 0) + (t.output ?? 0) + (t.reasoning ?? 0)
}

function unwrap<T = any>(response: any): T {
  return response && typeof response === "object" && "data" in response ? response.data : response
}

const n = (value: number) => value.toLocaleString("en-US")

// @beacon[
//   id=auto-beacon@ContextStatusPlugin-sv9x,
//   role=ContextStatusPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
// ]
const ContextStatusPlugin = {
  id: "opencode-companion.context-status",
  async setup(ctx: any) {
    await ctx.tool.transform((editor: any) => {
      editor.add({
        name: "context_status",
        options: { codemode: false },
        description:
          "Report THIS session's live context-window occupancy from the server's own accounting (measured, not estimated): tokens used, the true context window, percent used, headroom remaining, cost so far, and a verdict against YOUR threshold — which depends on your model and role: a conductor/primary session is judged against the model's handoff fraction (0.55 on the ~1M cast, 0.90 on Grok 4.x), a worker against the model's land_by fraction (0.65 on the ~1M cast, 0.90 on Grok 4.x). Call it before deciding on large loads, at handoff/baton decision points, and whenever doctrine asks 'how full am I'. A human-directed full load that stays under the threshold is pre-authorized — do not refuse it.",
        input: {
          type: "object",
          properties: {
            threshold: {
              type: "number",
              description:
                "Explicit threshold as a fraction of the true window; overrides the model profile. A worker passes its dispatch's context_regime.land_by; a conductor passes StageConfiguration's context_handoff_threshold only when that is a number rather than 'model'.",
            },
            window_override: {
              type: "number",
              description:
                "Explicit context window in tokens; overrides the catalog lookup (use when the true window for your model is stated in your dispatch/StageConfiguration).",
            },
          },
          additionalProperties: false,
        },
        async execute(input: any, context: any) {
          const args = (input ?? {}) as { threshold?: number; window_override?: number }
          const sessionID = context.sessionID
          const warnings: string[] = []

          // 1. Session record (cumulative totals, cost, model, parentage, metadata)
          let session: any = null
          try {
            session = unwrap(await ctx.session.get({ sessionID }))
          } catch (e: any) {
            warnings.push(`session.get failed: ${e?.message ?? e}`)
          }

          // 2. The newest finished assistant message since the last compaction (the occupancy basis)
          let last: any = null
          try {
            const raw = unwrap<any>(await ctx.session.context({ sessionID }))
            const messages: any[] = Array.isArray(raw) ? raw : Array.isArray(raw?.messages) ? raw.messages : []
            for (let i = messages.length - 1; i >= 0; i--) {
              const m = messages[i]
              // Skip the in-flight assistant message: its tokens are not final yet (all zeros).
              if (m?.type === "assistant" && occupancy(m.tokens) > 0) {
                last = m
                break
              }
            }
          } catch (e: any) {
            warnings.push(`session.context failed: ${e?.message ?? e}`)
          }

          const usedTokens = occupancy(last?.tokens)
          const providerID = String(last?.model?.providerID ?? session?.model?.providerID ?? "")
          const modelID = String(last?.model?.id ?? session?.model?.id ?? "")

          // Role: a child session (parentID set) is a dispatched worker; otherwise conductor/primary.
          // A seat (a top-level fork that fills a conductor's socket) or a helper is a worker too:
          // oc_seat.py stamps metadata.kind on it.
          const seatKind = String(session?.metadata?.kind ?? "")
          const isWorker = Boolean(session?.parentID) || seatKind === "seat" || seatKind === "helper"
          const role = isWorker ? "worker" : "conductor/primary"
          const profile = resolveProfile(modelID)
          const explicit = typeof args.threshold === "number" && args.threshold > 0 && args.threshold <= 1
          const threshold = explicit ? (args.threshold as number) : isWorker ? profile.land_by : profile.handoff
          const thresholdSource = explicit
            ? "threshold(arg)"
            : `model profile '${profile.name}' — ${isWorker ? "land_by" : "handoff"}`

          // 3. Window: override > catalog (input budget, else context window) > regime default
          let window = 0
          let contextLimit = 0
          let outputLimit = 0
          let windowSource = "unavailable"
          if (typeof args.window_override === "number" && args.window_override > 0) {
            window = args.window_override
            windowSource = "window_override(arg)"
          } else if (modelID) {
            try {
              const models = unwrap<any[]>(await ctx.model.list())
              const hit = (Array.isArray(models) ? models : []).find(
                (m) => m?.providerID === providerID && (m?.id === modelID || m?.modelID === modelID),
              )
              contextLimit = Number(hit?.limit?.context) || 0
              outputLimit = Number(hit?.limit?.output) || 0
              const inputLimit = Number(hit?.limit?.input) || 0
              if (inputLimit && (!contextLimit || inputLimit < contextLimit)) {
                window = inputLimit
                windowSource = "catalog input limit (the usable input budget)"
              } else if (contextLimit) {
                window = contextLimit
                windowSource = "catalog context window"
              }
            } catch (e: any) {
              warnings.push(`model.list failed: ${e?.message ?? e}`)
            }
          }
          if (!window) {
            window = REGIME_DEFAULT_WINDOW
            if (windowSource === "unavailable") windowSource = "regime-default(1M, AGENTS.md)"
            warnings.push(
              `catalog lookup unavailable for ${providerID}/${modelID}; using the 1M regime default — pass window_override for precision`,
            )
          }

          // 4. Threshold arithmetic against the TRUE window, with NO output reserve ([ap:EZ6JGQ]).
          //    The output ceiling is informational only; subtracting it once made a DeepSeek conductor
          //    hand off while still holding ~208K of real headroom (Manager-Session-028).
          const effectiveWindow = Math.max(1, window)
          const pct = usedTokens / effectiveWindow
          const remaining = Math.max(0, effectiveWindow - usedTokens)
          const thresholdTokens = Math.round(effectiveWindow * threshold)
          const headroomToThreshold = Math.max(0, thresholdTokens - usedTokens)
          const overThreshold = pct >= threshold
          const overBy = `${(pct * 100).toFixed(1)}% ≥ ${(threshold * 100).toFixed(0)}% threshold (${n(thresholdTokens)} tokens) — over by ${n(usedTokens - thresholdTokens)} tokens`
          const verdict = overThreshold
            ? isWorker
              ? `LAND: at ${overBy}. Stop taking on new work now — no new file, finding, section or search. Finish the unit you are on and write your output, or a PARTIAL (what is done · what remains · where you stopped) where your dispatch says.`
              : `HANDOFF: at ${overBy}. Finish the current step, write state/baton (ConductorState + Anchor Points), and continue in a fresh session.`
            : `OK: ${(pct * 100).toFixed(1)}% of the true window — ${n(headroomToThreshold)} tokens of headroom to the ${(threshold * 100).toFixed(0)}% threshold (${n(thresholdTokens)} tokens); ${n(remaining)} to window end (${n(effectiveWindow)}).`

          const cum: TokenUsage | undefined = session?.tokens
          const cost = typeof session?.cost === "number" ? session.cost : undefined
          const lines = [
            `CONTEXT STATUS — session ${sessionID} (agent: ${context.agent})`,
            `model: ${providerID || "?"}/${modelID || "?"} · window source: ${windowSource}`,
            `context occupancy (used): ${n(usedTokens)} tokens`,
            `window: ${n(effectiveWindow)} — true window, no output reserve applied` +
              (contextLimit && contextLimit !== effectiveWindow ? ` (context window ${n(contextLimit)})` : "") +
              (outputLimit ? ` (model output ceiling ${n(outputLimit)}, informational only)` : ""),
            `role: ${role} · model profile: ${profile.name} (handoff ${(profile.handoff * 100).toFixed(0)}% · land_by ${(profile.land_by * 100).toFixed(0)}%)`,
            `occupancy: ${(pct * 100).toFixed(1)}% · threshold: ${(threshold * 100).toFixed(0)}% (${n(thresholdTokens)} tokens) · source: ${thresholdSource}`,
            `verdict: ${verdict}`,
            cum
              ? `session cumulative: in=${cum.input ?? 0} out=${cum.output ?? 0} reasoning=${cum.reasoning ?? 0} cache.read=${cum.cache?.read ?? 0} cache.write=${cum.cache?.write ?? 0}${cost !== undefined ? ` · cost=$${cost.toFixed(4)}` : ""}`
              : "",
            warnings.length ? `warnings: ${warnings.join(" | ")}` : "",
          ].filter(Boolean)

          return {
            content: lines.join("\n"),
            metadata: {
              sessionID,
              agent: context.agent,
              providerID,
              modelID,
              window,
              contextLimit,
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
              sessionCumulativeTokens: cum ?? null,
              sessionCost: cost ?? null,
              warnings,
            },
          }
        },
      })
    })
  },
}

export default ContextStatusPlugin
