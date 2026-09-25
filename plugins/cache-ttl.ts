/**
 * cache-ttl.ts — OpenCode plugin: ask Anthropic for the 1-HOUR prompt-cache TTL.
 *
 * Why: the package system ([ap:AOHAS5] · docs [ap:MCC7MG]) warms a base package once and serves it
 * to many forked seats as cache READS. Anthropic's default TTL is 5 minutes (refreshed on each hit),
 * which forces a keep-alive ping every ~4 minutes to survive a human thinking between seats. The API
 * accepts `cache_control: {type: "ephemeral", ttl: "1h"}` (write price 2× base input instead of 1.25×;
 * reads unchanged), and the AI SDK inside OpenCode 1.18.30 understands `cacheControl.ttl` — but
 * OpenCode's own transform hardcodes `{type: "ephemeral"}` with no ttl on the system block and on the
 * last block of the last two messages. This plugin sets the ttl at the two hook points OpenCode
 * exposes and lets an empirical test decide whether it survives (warm → wait >5 min → fork → hit?).
 *
 * Anthropic rule to respect: when TTLs are mixed, 1h breakpoints must precede 5m ones in the prompt.
 * We therefore try to make EVERY breakpoint 1h (system via chat.params provider options, messages via
 * the messages transform). If the API rejects a mix (400), set OC_CACHE_TTL=off and restart.
 *
 * Switch: env OC_CACHE_TTL = "1h" (default) | "5m" | "off".  Anthropic-family providers only.
 * Install: listed in config/opencode.json plugin[] as "./plugins/cache-ttl.ts"; loads at server boot.
 */
import type { Plugin } from "@opencode-ai/plugin"

const TTL = (process.env.OC_CACHE_TTL ?? "1h").toLowerCase()
const ACTIVE = TTL === "1h" || TTL === "5m"
const CC = { type: "ephemeral" as const, ttl: TTL as "1h" | "5m" }

function isAnthropicish(provider: unknown, model: unknown): boolean {
  const p = String((provider as any)?.id ?? (provider as any)?.providerID ?? provider ?? "").toLowerCase()
  const m = String((model as any)?.id ?? (model as any)?.modelID ?? (model as any)?.api?.id ?? model ?? "").toLowerCase()
  return p.includes("anthropic") || m.includes("claude")
}

function stamp(target: any) {
  if (!target || typeof target !== "object") return
  const po = (target.providerOptions ??= {})
  po.anthropic = { ...(po.anthropic ?? {}), cacheControl: { ...CC } }
}

export const CacheTtlPlugin: Plugin = async () => {
  if (!ACTIVE) {
    return {}
  }
  return {
    // Per-call provider options (call-level anthropic.cacheControl — the SDK's schema accepts ttl here).
    "chat.params": async (input: any, output: any) => {
      try {
        if (!isAnthropicish(input?.provider, input?.model)) return
        output.options ??= {}
        output.options.anthropic = { ...(output.options.anthropic ?? {}), cacheControl: { ...CC } }
      } catch {
        /* never break a call over cache cosmetics */
      }
    },
    // Message-level: stamp the last two messages (OpenCode's own breakpoint positions) and their last part,
    // plus any system messages, so every breakpoint carries the same ttl.
    "experimental.chat.messages.transform": async (_input: any, output: any) => {
      try {
        const msgs: any[] = output?.messages
        if (!Array.isArray(msgs) || !msgs.length) return
        for (const m of msgs) if (m?.role === "system") stamp(m)
        const n = Math.min(2, msgs.length)
        for (let i = msgs.length - n; i < msgs.length; i++) {
          const m = msgs[i]
          stamp(m)
          if (Array.isArray(m?.content) && m.content.length) stamp(m.content[m.content.length - 1])
        }
      } catch {
        /* never break a call over cache cosmetics */
      }
    },
  }
}

export default CacheTtlPlugin
