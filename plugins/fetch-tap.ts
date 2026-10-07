/**
 * fetch-tap.ts — OpenCode plugin: log every outbound model request OpenCode makes, observe only
 * (Manager-Session-135, [ap:Z6FSSY]).
 *
 * WHY. With the ChatGPT (subscription) login, OpenCode's built-in Codex auth plugin
 * (src/plugin/openai/codex.ts) sends OpenAI traffic straight to the hard-coded
 * https://chatgpt.com/backend-api/codex/responses, ignoring the provider baseURL that routes every other
 * provider through our payload proxy (proxy/oc_payload_proxy.py). So the proxy's log and its 429 backoff no
 * longer see that traffic. Plugins run inside the OpenCode process, and code there looks the global `fetch`
 * up at each request (proven for MCP by mcp-fetch-timeout.ts), so wrapping `globalThis.fetch` sees ALL
 * outbound traffic, whatever URL OpenCode chose.
 *
 * WHAT (step 1, this file). Observe only: one JSON line per outbound request to
 * $XDG_STATE_HOME/opencode-fetch-tap/requests.jsonl (default ~/.local/state/…): time, method, origin+path
 * (never the query string), status, milliseconds to response headers, and the session id header if present.
 * MCP traffic (the Workflowy daemon) and calls to OpenCode's own server are skipped. Bodies are never read,
 * so streams are untouched. Rotates at 10 MB.
 * STEP 2 (not built yet): redirect chatgpt.com/backend-api/codex/* to the payload proxy, so the proxy logs it
 * and applies its 429 backoff, exactly as for API traffic.
 *
 * Install: plugins/*.ts are copied to ~/.config/opencode/plugins/ by the restart script and this file is
 * listed in config/opencode.json plugin[]; it goes live at the next OpenCode restart.
 */
import type { Plugin } from "@opencode-ai/plugin"
import { appendFileSync, mkdirSync, renameSync, statSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

const STATE_KEY = Symbol.for("opencode-companion.fetch-tap")
const DIR = join(process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "opencode-fetch-tap")
const LOG = join(DIR, "requests.jsonl")
const ROTATE_BYTES = 10 * 1024 * 1024

function requestUrl(input: unknown): string | undefined {
  if (typeof input === "string") return input
  if (input instanceof URL) return input.href
  if (input && typeof (input as Request).url === "string") return (input as Request).url
  return undefined
}

function header(input: unknown, init: RequestInit | undefined, name: string): string | undefined {
  for (const h of [init?.headers, input instanceof Request ? input.headers : undefined]) {
    if (!h) continue
    try {
      const v = new Headers(h as HeadersInit).get(name)
      if (v) return v
    } catch {}
  }
  return undefined
}

function skip(url: URL, input: unknown, init: RequestInit | undefined): boolean {
  if (header(input, init, "mcp-protocol-version")) return true // MCP traffic
  if (url.port === "8766") return true // the Workflowy MCP daemon
  if ((url.hostname === "127.0.0.1" || url.hostname === "localhost") && url.port === "4096") return true // OpenCode itself
  return false
}

function write(entry: Record<string, unknown>) {
  try {
    mkdirSync(DIR, { recursive: true })
    try {
      if (statSync(LOG).size > ROTATE_BYTES) renameSync(LOG, LOG + ".1")
    } catch {}
    appendFileSync(LOG, JSON.stringify(entry) + "\n")
  } catch {}
}

function install() {
  const g = globalThis as any
  if (g[STATE_KEY]) return
  const original: typeof fetch = g.fetch

  const wrapped = async function (input: any, init?: any) {
    let url: URL | undefined
    try {
      url = new URL(requestUrl(input) ?? "")
    } catch {}
    if (!url || skip(url, input, init)) return original(input, init)
    const t0 = Date.now()
    const base = {
      t: new Date().toISOString(),
      method: init?.method ?? (input instanceof Request ? input.method : "GET"),
      url: url.origin + url.pathname,
      session: header(input, init, "x-session-id") ?? header(input, init, "session_id"),
    }
    try {
      const res = await original(input, init)
      write({ ...base, status: res.status, ms: Date.now() - t0 })
      return res
    } catch (e) {
      write({ ...base, error: String(e), ms: Date.now() - t0 })
      throw e
    }
  } as typeof fetch
  // Keep Bun's extras (fetch.preconnect) reachable through the wrapper.
  for (const k of Object.keys(original)) (wrapped as any)[k] = (original as any)[k]
  if (typeof (original as any).preconnect === "function")
    (wrapped as any).preconnect = (original as any).preconnect.bind(original)

  g.fetch = wrapped
  g[STATE_KEY] = true
  write({ t: new Date().toISOString(), installed: true, pid: process.pid })
}

export const FetchTapPlugin: Plugin = async () => {
  install()
  return {}
}

export default FetchTapPlugin
