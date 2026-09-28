/**
 * mcp-fetch-timeout.ts — OpenCode plugin: no five-minute timeout on MCP calls.
 *
 * THE PROBLEM (Manager-Session-081, [ap:TCQ45Q]; program [ap:FK0J3X]).
 * OpenCode is a compiled Bun executable (1.18.32 embeds Bun 1.3.14), and Bun's `fetch`
 * gives up on any request that stays silent for 300 seconds, unless the request passes
 * Bun's own `timeout: false`. OpenCode's MCP client (src/mcp/index.ts) builds
 * `new StreamableHTTPClientTransport(url, { authProvider, requestInit })` with no custom
 * `fetch`, so every call to a remote MCP server (Dan's Workflowy daemon) inherits the
 * 300 s: an MCP call silent for longer loses its reply. With an SSE response the SDK
 * only logs "SSE stream disconnected" and never rejects the call, so the tool sits
 * "running" until `experimental.mcp_timeout` (1 h) fires. OpenCode already passes
 * `timeout: false` for its PROVIDER fetches (src/provider/provider.ts, "see
 * oven-sh/bun#16682"), just not for MCP.
 *
 * THE FIX. MCP SDK 1.29.0 looks the global `fetch` up at EACH request
 * (`(this._fetch ?? fetch)(this._url, init)` in client/streamableHttp.js), not at
 * construction, so wrapping `globalThis.fetch` here reaches every MCP request whatever
 * the load order (and plugins load first anyway: project/bootstrap.ts runs plugin.init()
 * before anything else). The wrapper adds `timeout: false` ONLY when:
 *   (a) the request is MCP traffic: its URL is the `url` of a `type: "remote"` MCP server
 *       in the config (collected by the `config` hook), OR it carries the
 *       `mcp-protocol-version` header the MCP spec requires on every request after
 *       `initialize` (a fallback in case the config shape changes on an upgrade); and
 *   (b) the caller did not set a `timeout` of its own.
 * Everything else (provider calls, webfetch, the SDK's own OAuth calls) passes through
 * untouched and keeps Bun's default. OpenCode's `experimental.mcp_timeout` still bounds
 * a call to a dead server: it is the SDK's request timer, independent of fetch.
 *
 * Installed wrapper is idempotent per process (a Symbol.for key on globalThis), so a
 * second instance (another directory) only adds its URLs. Proof harness (no OpenCode
 * restart): C:\temp\hang_repro\mcp_probe.ts + mcp_silent_server.py, see the fix note in
 * [ap:OULHH9]. Install: plugins/*.ts are copied to ~/.config/opencode/plugins/ by the
 * restart script and this file is listed in config/opencode.json plugin[]; it goes live
 * at the next OpenCode restart.
 */
import type { Plugin } from "@opencode-ai/plugin"

const STATE_KEY = Symbol.for("opencode-companion.mcp-fetch-timeout")

interface WrapperState {
  urls: Set<string> // normalized origin+pathname of every remote MCP server
  original: typeof fetch
  hits: number // requests that got timeout:false (for probes)
}

/** origin + pathname, no trailing slash, no query/hash: the key a request URL is matched on. */
function normalize(u: string | URL): string | undefined {
  try {
    const url = typeof u === "string" ? new URL(u) : u
    return (url.origin + url.pathname).replace(/\/+$/, "")
  } catch {
    return undefined
  }
}

/** Every `type: "remote"` MCP entry's url, whether the config nests them under `mcp` or `mcp.servers`. */
function collectRemoteUrls(node: unknown, out: Set<string>, depth = 0): void {
  if (!node || typeof node !== "object" || depth > 3) return
  const entry = node as Record<string, unknown>
  if (entry.type === "remote" && typeof entry.url === "string") {
    const key = normalize(entry.url)
    if (key) out.add(key)
    return
  }
  for (const value of Object.values(entry)) collectRemoteUrls(value, out, depth + 1)
}

function requestUrl(input: unknown): string | undefined {
  if (typeof input === "string") return input
  if (input instanceof URL) return input.href
  if (input && typeof (input as Request).url === "string") return (input as Request).url
  return undefined
}

function hasMcpHeader(input: unknown, init: RequestInit | undefined): boolean {
  const probe = (h: unknown) => {
    if (!h) return false
    try {
      return new Headers(h as HeadersInit).has("mcp-protocol-version")
    } catch {
      return false
    }
  }
  return probe(init?.headers) || (input instanceof Request && probe(input.headers))
}

function install(): WrapperState {
  const g = globalThis as any
  if (g[STATE_KEY]) return g[STATE_KEY] as WrapperState
  const original: typeof fetch = g.fetch
  const state: WrapperState = { urls: new Set(), original, hits: 0 }

  const wrapped = function (input: any, init?: any) {
    if (init?.timeout === undefined) {
      const key = normalize(requestUrl(input) ?? "")
      if ((key && state.urls.has(key)) || hasMcpHeader(input, init)) {
        state.hits++
        return original(input, { ...init, timeout: false } as any)
      }
    }
    return original(input, init)
  } as typeof fetch
  // Keep Bun's extras (fetch.preconnect) reachable through the wrapper.
  for (const k of Object.keys(original)) (wrapped as any)[k] = (original as any)[k]
  if (typeof (original as any).preconnect === "function")
    (wrapped as any).preconnect = (original as any).preconnect.bind(original)

  g.fetch = wrapped
  g[STATE_KEY] = state
  return state
}

// @beacon[
//   id=auto-beacon@McpFetchTimeoutPlugin-m5f0,
//   role=McpFetchTimeoutPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
// ]
export const McpFetchTimeoutPlugin: Plugin = async () => {
  const state = install()
  return {
    config: async (cfg: any) => {
      collectRemoteUrls(cfg?.mcp, state.urls)
    },
  }
}

export default McpFetchTimeoutPlugin
