/**
 * Metadata-only Anthropic request hook: sends the session's stamped lifetime class to the local payload proxy for
 * cache TTL selection. It never sends a private header to a direct provider URL and moves no bytes. No I/O.
 */
import { isProxyUrl, loadProxyWireContract, loadSessionMetadataSchema } from "./companion-schema.ts"

const WIRE = loadProxyWireContract()
const SESSION_SCHEMA = loadSessionMetadataSchema()
const VALID_CLASSES = new Set(SESSION_SCHEMA.lifetime_classes)
const MAX_CACHE = 4096

/** The proxy's private lifetime-class header, from config/proxy_wire_contract.json. */
export const LIFETIME_CLASS_HEADER: string = WIRE.lifetime_class_header

/** True only when baseURL targets the local payload proxy on loopback. @param {any} baseURL */
export function proxyRoute(baseURL) {
  return isProxyUrl(baseURL)
}

const lifetimeCache = new Map<string, string>()

/** Drop every cached session class, so the next hook call re-reads session metadata (tests and probes). */
export function resetLifetimeClassCache(): void {
  lifetimeCache.clear()
}

// @beacon[
//   id=opc-proxy@applyAnthropicCacheRole,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Reads the session's stamped metadata.lifetime_class and stamps the proxy's lifetime-class header on local-proxy Anthropic model.request events, caching only immutable non-base classes so a base session promotes on its very next turn; absent metadata falls back to the unstamped agent table, a direct URL is untouched, and a session.get error fails open with no header.,
// ]
/** Stamp the lifetime-class header on proxied Anthropic requests from the session's stamped class. @param {any} event @param {any} ctx */
export async function applyAnthropicCacheRole(event: any, ctx?: any): Promise<void> {
  if (event?.model?.providerID !== "anthropic" || !isProxyUrl(event.baseURL)) return
  const sid = typeof event.sessionID === "string" && event.sessionID ? event.sessionID : ""
  const agent = typeof event.agent === "string" ? event.agent.trim() : ""
  const unstamped = (): string | undefined => {
    const fallback = SESSION_SCHEMA.unstamped_agent_lifetime_class?.[agent]
    return typeof fallback === "string" && VALID_CLASSES.has(fallback) ? fallback : undefined
  }
  let lifetimeClass: string | undefined
  if (sid && lifetimeCache.has(sid)) {
    lifetimeClass = lifetimeCache.get(sid)
  } else if (sid && typeof ctx?.session?.get === "function") {
    let session: any
    try {
      const result = await ctx.session.get({ sessionID: sid })
      session = result && typeof result === "object" && "data" in result ? result.data : result
    } catch {
      // Fail open: an unreadable session omits the header, so the proxy keeps its 5m default.
      return
    }
    const raw = session?.metadata?.lifetime_class
    if (typeof raw === "string" && VALID_CLASSES.has(raw)) {
      lifetimeClass = raw
      // Never cache "base": warm-base promotion must flip on the very next turn.
      if (raw !== "base") {
        if (lifetimeCache.size >= MAX_CACHE) lifetimeCache.delete(lifetimeCache.keys().next().value!)
        lifetimeCache.set(sid, raw)
      }
    } else {
      lifetimeClass = unstamped()
    }
  } else {
    lifetimeClass = unstamped()
  }
  if (!lifetimeClass) return
  const headers = event.headers ?? (event.headers = {})
  headers[LIFETIME_CLASS_HEADER] = lifetimeClass
}

// @beacon[
//   id=opc-proxy@AnthropicCacheRolePlugin,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Registers the metadata-only model.request hook for Anthropic so the local payload proxy reads the typed, stamped lifetime class instead of prompt-text markers or a forwarded agent name.,
// ]
const AnthropicCacheRolePlugin = {
  id: "opencode-companion.anthropic-cache-role",
  async setup(ctx: any) {
    await ctx.session.hook("model.request", (event: any) => applyAnthropicCacheRole(event, ctx), {
      providerID: "anthropic",
    })
  },
}

export default AnthropicCacheRolePlugin
