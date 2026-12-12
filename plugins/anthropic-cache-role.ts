/** Metadata-only Anthropic request hook: sends OpenCode's agent name to the local payload proxy for cache TTL selection.
 * Never sends the private header to non-proxy URLs; the proxy strips x-oc-agent before forwarding upstream. No I/O. */
export const PROXY_AGENT_HEADER = "x-oc-agent"

/** True only when baseURL targets the local payload proxy on loopback. @param {any} baseURL */
export function proxyRoute(baseURL) {
  if (typeof baseURL !== "string" || !baseURL) return false
  try {
    const u = new URL(baseURL)
    const proxy = new URL(process.env.OC_PROXY_URL || `http://127.0.0.1:${process.env.OC_PROXY_PORT || "4097"}`)
    const local = new Set(["127.0.0.1", "localhost", "::1"])
    return u.protocol === "http:" && local.has(u.hostname) && u.port === (proxy.port || "80")
  } catch {
    return false
  }
}

// @beacon[
//   id=opc-proxy@applyAnthropicCacheRole,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Stamps the typed OpenCode agent name in x-oc-agent on local-proxy Anthropic model.request events so oc_payload_proxy chooses Manager/Conductor cache TTL without scanning prompt text; never mutates direct upstream requests.,
// ]
/** Stamp x-oc-agent on proxied Anthropic requests. @param {any} event */
export function applyAnthropicCacheRole(event) {
  if (event?.model?.providerID !== "anthropic" || !proxyRoute(event.baseURL)) return
  const agent = typeof event.agent === "string" ? event.agent.trim() : ""
  if (!agent) return
  const headers = event.headers ?? (event.headers = {})
  headers[PROXY_AGENT_HEADER] = agent
}

// @beacon[
//   id=opc-proxy@AnthropicCacheRolePlugin,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Registers the metadata-only model.request hook for Anthropic so the local payload proxy reads typed agent identity (x-oc-agent) instead of prompt-text markers.,
// ]
const AnthropicCacheRolePlugin = {
  id: "opencode-companion.anthropic-cache-role",
  async setup(ctx) {
    await ctx.session.hook("model.request", applyAnthropicCacheRole, { providerID: "anthropic" })
  },
}

export default AnthropicCacheRolePlugin
