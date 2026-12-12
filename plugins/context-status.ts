/**
 * context-status.ts — OpenCode plugin: the `context_status` tool.
 *
 * Gives agents MEASURED context-window self-knowledge (the D2 item, [ap:IA0TO3] / [ap:EZ6JGQ]):
 * tokens used, the true window, percent occupied, remaining headroom, and a verdict against a
 * TARGET that depends on the MODEL and on the ROLE. Called with NO arguments by everyone:
 *   - conductor → the model's `conductor` fraction (default max(0.70, handoff); HANDOFF verdict)
 *   - primary session → the model's `handoff` fraction (HANDOFF verdict)
 *   - worker (a child session, or a session whose metadata.kind is seat | helper — oc_seat.py)
 *                                 → the model's `land_by` fraction (normally LAND verdict)
 * Target precedence: the `threshold` argument (an override, normally never passed) › the session's
 * metadata.context_target (stamped at launch: `oc_seat fork --target`, `oc_launch --target`) › the profile.
 * The per-model profiles live in the JSON block below, the ONE machine-readable home of them
 * (Dan's rulings, [ap:8U53VS] · [ap:0AXZZ8]); `oc_seat resume` and the Claude host read the
 * same block from this file. The cast page [ap:DDXU5A] mirrors it; edit here first.
 *
 * Data sources (server-side, on demand, no cache impact):
 *   - ctx.session.context → the messages since the last compaction; the newest finished assistant
 *     message's tokens are the occupancy, measured as OpenCode measures it for compaction
 *     (input + cache.read + cache.write + output + reasoning)
 *   - ctx.session.get     → cumulative tokens, cost, parentID, metadata
 *   - ctx.model.list      → the catalog limits: `limit.input` (the usable input budget, when the
 *     model has one smaller than its window) else `limit.context`. A profile's `window` beats the
 *     catalog; the window_override argument beats both; the 1M regime default is the last resort.
 *     The ChatGPT plan's real ceiling (872K) is set as those models' `limit` in config/opencode.json,
 *     so the catalog lookup returns it: it is a setting, never hard-coded here.
 */

const REGIME_DEFAULT_WINDOW = 1_000_000 // fallback only, used when the catalog lookup fails

/**
 * Per-model context profiles: fractions of the TRUE window. One row per model family in the cast.
 *   conductor: a Conductor's handoff target (optional; defaults to max(0.70, handoff)).
 *   handoff: a primary session's handoff target (a fraction).
 *   land_by: where a worker aims to stop taking on new work and land (output or PARTIAL; a fraction).
 *   handoff_tokens / land_by_tokens: optional ABSOLUTE token targets instead of fractions (no row uses them
 *            now); the fraction is then worked out at run time against the window.
 *   window:  the real ceiling in tokens, when the catalog's is wrong (optional; prefer the config limit).
 *   note:    shown to the agent in the output, to explain an unusual target (optional).
 * GPT primary sessions hand off at 0.65 and workers land by 0.70: the readable-prose rule, its late reminder and medium
 * verbosity, not an earlier cutoff, are what keep its long-context prose readable. These are advice, not a hard limit
 * or a guarantee of readable output. Other primary/worker targets remain 0.60 / 0.65.
 * Conductors target 0.70 unless the row's handoff is higher. xAI caps
 * Grok 4.x at 500K where it is still reliable, so Grok runs close to its window.
 * Exact `ids` lookup runs first (full `provider/model` or bare model id), then `match` regex fallback
 * (case-insensitive); the last row is the fallback for a model with no row of its own.
 * The block between the markers must stay plain JSON: oc_seat.py parses it.
 */
// Gemini 4 Neon / Antigravity sessions do not use this OpenCode plugin table: they never run through OpenCode or
// load this plugin. Their planning reference is authoritative elsewhere: 498,303 (the highest occupancy whose recall
// was verified intact) and the 90% advisory target (448,472) live in config/native-quick-workers.json and are read by
// scripts/claude_headless/agy_context.py; Antigravity compacts natively near 512K whatever window it reports.
// </context-profiles> is the parser's bound (oc_common.py): keep comments outside the markers, and add no Neon row.
// <context-profiles>
const CONTEXT_PROFILE_DATA = [
  { "name": "GPT-6.2 Sol and Astra", "ids": ["gpt-6.2-sol", "gpt-6.2-sol-fast", "gpt-6.2-astra", "openai/gpt-6.2-sol", "openai/gpt-6.2-sol-fast", "openai/gpt-6.2-astra"], "match": "gpt-6\\.2-(sol|astra)", "window": 872000, "conductor": 0.70, "handoff": 0.65, "land_by": 0.70, "note": "The harness retains its 872K operating cap; upstream API limits and subscription defaults are separate, not a measured ceiling proof." },
  { "name": "GPT-6 / GPT-6.1 (Astra, Sol, Luna)", "ids": ["gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-6.1-sol", "gpt-6.1-sol-fast", "openai/gpt-6-astra", "openai/gpt-6-sol", "openai/gpt-6-luna", "openai/gpt-6.1-sol", "openai/gpt-6.1-sol-fast"], "match": "gpt-(6|5\\.6)", "conductor": 0.70, "handoff": 0.65, "land_by": 0.70 },
  { "name": "grok-4.x (window already cut at the reliable point)", "ids": ["grok-4.6", "grok-4.7", "x-ai/grok-4.6", "x-ai/grok-4.7"], "match": "grok-4", "window": 500000, "conductor": 0.9, "handoff": 0.9, "land_by": 0.9 },
  { "name": "Claude Opus 5.5", "ids": ["claude-opus-5-5", "claude-opus-5.5", "anthropic/claude-opus-5-5", "anthropic/claude-opus-5.5"], "match": "claude-opus-5[-.]5", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Claude Opus 5", "ids": ["claude-opus-5", "anthropic/claude-opus-5"], "match": "claude-opus-5(?![-.]5)", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Claude Fable 5.1", "ids": ["claude-fable-5-1", "claude-fable-5.1", "anthropic/claude-fable-5-1", "anthropic/claude-fable-5.1"], "match": "claude-fable-5[-.]1", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Claude Fable 5.2", "ids": ["claude-fable-5-2", "claude-fable-5.2", "anthropic/claude-fable-5-2", "anthropic/claude-fable-5.2"], "match": "claude-fable-5[-.]2", "window": 1000000, "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Claude Haiku 5.5", "ids": ["claude-haiku-5-5", "claude-haiku-5.5", "anthropic/claude-haiku-5-5", "anthropic/claude-haiku-5.5"], "match": "claude-haiku-5[-.]5", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "DeepSeek V4.1", "ids": ["deepseek-v4.1", "deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash-1017"], "match": "deepseek-v4\\.1", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Gemini 3.8", "ids": ["gemini-3.8", "gemini-3.8-flash", "google/gemini-3.8-flash"], "match": "gemini-3\\.8", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "GLM-5.4", "ids": ["glm-5.4", "zai-coding-plan/glm-5.4"], "match": "glm-5\\.4$", "window": 1000000, "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "GLM-5.3", "ids": ["glm-5.3", "glm-5.3-flash", "z-ai/glm-5.3-flashx", "z-ai/glm-5.3-prime"], "match": "glm-5\\.3", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Kimi K3", "ids": ["kimi-k3", "moonshotai/kimi-k3"], "match": "kimi-k3", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Kimi K3.1 Pro (Kimi Code plan)", "ids": ["k3.1-pro", "kimi-code-plan-global/k3.1-pro"], "match": "k3\\.1-pro", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "Qwen 3.8 Max", "ids": ["qwen3.8", "qwen/qwen3.8-max-0902"], "match": "qwen3\\.8", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65 },
  { "name": "fallback (a model with no row of its own)", "match": ".*", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65, "fallback": true }
]
// </context-profiles>

interface ContextProfile {
  name: string
  ids?: string[]
  match: string
  conductor?: number
  handoff?: number
  land_by?: number
  handoff_tokens?: number
  land_by_tokens?: number
  window?: number
  note?: string
  fallback?: boolean
}

/** Role targets as fractions of THIS window; a missing Conductor target follows max(0.70, handoff). */
function targetFractions(p: ContextProfile, window: number): { conductor: number; handoff: number; land_by: number } {
  const w = Math.max(1, window)
  const handoff = p.handoff_tokens ? p.handoff_tokens / w : (p.handoff ?? 0.60)
  return {
    conductor: p.conductor ?? Math.max(0.70, handoff),
    handoff,
    land_by: p.land_by_tokens ? p.land_by_tokens / w : (p.land_by ?? 0.65),
  }
}

const CONTEXT_PROFILES = (CONTEXT_PROFILE_DATA as ContextProfile[]).map((p) => ({
  ...p,
  idSet: new Set((p.ids ?? []).map((id) => id.toLowerCase())),
  re: new RegExp(p.match, "i"),
}))

// @beacon[
//   id=auto-beacon@resolveProfile-uyqa,
//   role=resolveProfile,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Resolves a model to its context profile by exact table ids first (provider/model or model id), then pattern fallback.,
// ]
function resolveProfile(modelID: string, providerID?: string) {
  const model = (modelID || "").toLowerCase()
  const full = providerID ? `${providerID.toLowerCase()}/${model}` : ""
  if (model) {
    const exact = CONTEXT_PROFILES.find((p) => !p.fallback && ((full && p.idSet.has(full)) || p.idSet.has(model)))
    if (exact) return exact
  }
  return CONTEXT_PROFILES.find((p) => p.re.test(modelID)) ?? CONTEXT_PROFILES[CONTEXT_PROFILES.length - 1]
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

/** Read one current instant, not the older model call used to measure occupancy. */
function clockReading() {
  const instant = new Date()
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23", timeZoneName: "short",
  }).formatToParts(instant).map((part) => [part.type, part.value]))
  return {
    utc: instant.toISOString(),
    local: `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second} ${parts.timeZoneName}`,
    timezone: "America/New_York",
  }
}

// @beacon[
//   id=auto-beacon@ContextStatusPlugin-sv9x,
//   role=ContextStatusPlugin,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Reports measured occupancy with distinct Conductor primary and worker targets from the shared table beside current UTC and New York clocks; explicit launch and argument overrides remain authoritative.,
// ]
const ContextStatusPlugin = {
  id: "opencode-companion.context-status",
  async setup(ctx: any) {
    await ctx.tool.transform((editor: any) => {
      editor.add({
        name: "context_status",
        options: { codemode: false },
        description:
          "Call it with NO arguments: it knows your session, model and role and reports measured context occupancy, true window, headroom, cost, the current UTC and New York clock, and a verdict against your handoff/landing target (or launch override). Targets, not walls: finish the thing in hand before landing or handing off. Call before large loads, at handoff decisions and whenever instructed. A human-directed full load under the target is pre-authorized; do not refuse it.",
        input: {
          type: "object",
          properties: {
            threshold: {
              type: "number",
              description:
                "Override only; normally never passed. A target as a fraction of the true window, replacing the default or stamped target; no metadata is changed.",
            },
            window_override: {
              type: "number",
              description:
                "Override only; normally never passed. The context window in tokens, replacing the profile's and the catalog's.",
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

           // Workers keep their landing profile even if their fork inherited a Conductor agent.
           // oc_launch stamps kind=conductor; the agent also identifies legacy unstamped Conductors.
           const seatKind = String(session?.metadata?.kind ?? "")
           const isWorker = Boolean(session?.parentID) || seatKind === "seat" || seatKind === "helper"
           const isConductor = !isWorker && (seatKind === "conductor" || context.agent === "conductor" || session?.agent === "conductor")
           const role = isWorker ? "worker" : isConductor ? "conductor" : "primary"
           const profile = resolveProfile(modelID, providerID)
           if (profile.fallback) warnings.push(`no profile for model '${modelID}': using the fallback role targets`)

          // 3. Window: override > profile window > catalog (input budget, else context window) > regime default
          let window = 0
          let contextLimit = 0
          let outputLimit = 0
          let windowSource = "unavailable"
          if (typeof args.window_override === "number" && args.window_override > 0) {
            window = args.window_override
            windowSource = "window_override(arg)"
          } else if (profile.window) {
            window = profile.window
            windowSource = `model profile '${profile.name}' (the real ceiling)`
          }
          if (modelID) {
            try {
              const models = unwrap<any[]>(await ctx.model.list())
              const hit = (Array.isArray(models) ? models : []).find(
                (m) => m?.providerID === providerID && (m?.id === modelID || m?.modelID === modelID),
              )
              contextLimit = Number(hit?.limit?.context) || 0
              outputLimit = Number(hit?.limit?.output) || 0
              const inputLimit = Number(hit?.limit?.input) || 0
              if (window) {
                // the window is already set (override or profile); the catalog only informs
              } else if (inputLimit && (!contextLimit || inputLimit < contextLimit)) {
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

          // 3b. The target: the override argument > a target stamped at launch > the profile (token targets are
          //     divided by THIS window, so they follow the window wherever it comes from).
          const fractions = targetFractions(profile, window)
          const explicit = typeof args.threshold === "number" && args.threshold > 0 && args.threshold <= 1
          const stamped = Number(session?.metadata?.context_target)
          const hasStamp = Number.isFinite(stamped) && stamped > 0 && stamped <= 1
           const targetKey = isWorker ? "land_by" : isConductor ? "conductor" : "handoff"
           const threshold = explicit ? (args.threshold as number) : hasStamp ? stamped : fractions[targetKey]
           const tokenTarget = isWorker ? profile.land_by_tokens : isConductor ? undefined : profile.handoff_tokens
          const thresholdSource = explicit
            ? "threshold(arg)"
            : hasStamp
              ? "set for this session at launch (metadata.context_target)"
               : `model profile '${profile.name}' — ${targetKey}` +
                (tokenTarget ? ` = ${n(tokenTarget)} tokens of the ${n(window)} window` : "")

          // 4. Threshold arithmetic against the TRUE window, with NO output reserve ([ap:EZ6JGQ]).
          //    The output ceiling is informational only; subtracting it once made a DeepSeek conductor
          //    hand off while still holding ~208K of real headroom (Manager-Session-028).
          const effectiveWindow = Math.max(1, window)
          const pct = usedTokens / effectiveWindow
          const remaining = Math.max(0, effectiveWindow - usedTokens)
          const thresholdTokens = Math.round(effectiveWindow * threshold)
          const headroomToThreshold = Math.max(0, thresholdTokens - usedTokens)
          const overThreshold = pct >= threshold
          const overBy = `${(pct * 100).toFixed(1)}% ≥ ${(threshold * 100).toFixed(0)}% target (${n(thresholdTokens)} tokens), over by ${n(usedTokens - thresholdTokens)} tokens`
          const verdict = overThreshold
            ? isWorker
              ? `LAND: at ${overBy}. Take on no new work (no new file, finding, section or search). Finish the thing you are on (going over to do that is fine), then write your output, or a PARTIAL (what is done · what remains · where you stopped) where your dispatch says.`
              : `HANDOFF: at ${overBy}. Finish the current step (going over to do that is fine), then write state/baton (ConductorState + Anchor Points) and continue in a fresh session.`
            : `OK: ${(pct * 100).toFixed(1)}% of the true window, ${n(headroomToThreshold)} tokens of headroom to your ${(threshold * 100).toFixed(0)}% target (${n(thresholdTokens)} tokens); ${n(remaining)} to window end (${n(effectiveWindow)}).`

          const cum: TokenUsage | undefined = session?.tokens
          const cost = typeof session?.cost === "number" ? session.cost : undefined
          const clock = clockReading()
          const lines = [
            `CONTEXT STATUS — session ${sessionID} (agent: ${context.agent})`,
            `current time: ${clock.local} (${clock.timezone}) · UTC: ${clock.utc}`,
            `model: ${providerID || "?"}/${modelID || "?"} · window source: ${windowSource}`,
            `context occupancy (used): ${n(usedTokens)} tokens`,
            `window: ${n(effectiveWindow)} — true window, no output reserve applied` +
              (contextLimit && contextLimit !== effectiveWindow ? ` (context window ${n(contextLimit)})` : "") +
              (outputLimit ? ` (model output ceiling ${n(outputLimit)}, informational only)` : ""),
             `role: ${role} · model profile: ${profile.name} (conductor ${(fractions.conductor * 100).toFixed(0)}% · handoff ${(fractions.handoff * 100).toFixed(0)}% · land_by ${(fractions.land_by * 100).toFixed(0)}%` +
              (profile.handoff_tokens ? ` = ${n(profile.handoff_tokens)} · ${n(profile.land_by_tokens ?? 0)} tokens` : "") +
              ")",
            `occupancy: ${(pct * 100).toFixed(1)}% · your target: ${(threshold * 100).toFixed(0)}% (${n(thresholdTokens)} tokens) · source: ${thresholdSource}`,
            `verdict: ${verdict}`,
            profile.note ? `note: ${profile.note}` : "",
            cum
              ? `session cumulative: in=${cum.input ?? 0} out=${cum.output ?? 0} reasoning=${cum.reasoning ?? 0} cache.read=${cum.cache?.read ?? 0} cache.write=${cum.cache?.write ?? 0}${cost !== undefined ? ` · cost=$${cost.toFixed(4)}` : ""}`
              : "",
            warnings.length ? `warnings: ${warnings.join(" | ")}` : "",
          ].filter(Boolean)

          return {
            content: lines.join("\n"),
            metadata: {
              sessionID,
              clock,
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
               profile: { name: profile.name, conductor: fractions.conductor, handoff: fractions.handoff, land_by: fractions.land_by, handoff_tokens: profile.handoff_tokens ?? null, land_by_tokens: profile.land_by_tokens ?? null },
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
