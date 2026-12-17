/**
 * Stateless Anthropic request hook: stamps `x-oc-agent` solely from the request's own declared
 * `event.agent` on proxied Anthropic model.request events for local payload proxy TTL dispatch.
 * Never reads session metadata, keeps no cache, never stamps direct provider URLs, and propagates errors visibly.
 */
import { isProxyUrl, loadProxyWireContract } from "./companion-schema.ts"

// Fail-closed at module load if proxy_wire_contract.json is missing or malformed.
loadProxyWireContract()

/** Private agent header consumed and stripped by the local payload proxy. */
export const AGENT_HEADER = "x-oc-agent"

/** True only when baseURL targets the local payload proxy on loopback. */
export function proxyRoute(baseURL: unknown): boolean {
  return isProxyUrl(baseURL)
}

// @beacon[
//   id=opc-proxy@applyAnthropicCacheRole,
//   slice_labels=opc-basic,opc-proxy-plugins,opc-opencode-sessions,
//   kind=ast,
//   comment=Stamps x-oc-agent solely from event.agent on proxied Anthropic model.request events; omits the header when event.agent is absent, leaves direct URLs untouched, performs zero session.metadata reads or caching, and propagates errors visibly.,
// ]
export function applyAnthropicCacheRole(event: any): void {
  if (event?.model?.providerID !== "anthropic" || !isProxyUrl(event.baseURL)) return
  const agent = typeof event.agent === "string" ? event.agent.trim() : ""
  if (!agent) return
  const headers = event.headers ?? (event.headers = {})
  headers[AGENT_HEADER] = agent
}

// @beacon[
//   id=opc-proxy@AnthropicCacheRolePlugin,
//   slice_labels=opc-basic,opc-proxy-plugins,opc-opencode-sessions,
//   kind=ast,
//   comment=Registers the stateless Anthropic model.request hook that stamps x-oc-agent from event.agent alone for the local payload proxy.,
// ]
const AnthropicCacheRolePlugin = {
  id: "opencode-companion.anthropic-cache-role",
  async setup(ctx: any) {
    await ctx.session.hook("model.request", (event: any) => applyAnthropicCacheRole(event), {
      providerID: "anthropic",
    })
  },
}

export default AnthropicCacheRolePlugin
