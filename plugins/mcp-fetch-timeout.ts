/**
 * mcp-fetch-timeout.ts — OpenCode plugin: no five-minute timeout on MCP calls.
 *
 * THE PROBLEM ([ap:TCQ45Q]). OpenCode is a compiled Bun executable, and Bun's `fetch` gives up on
 * any request that stays silent for about six minutes (Bun 1.4.2: 360–380 s) unless the request
 * passes Bun's own `timeout: false`. OpenCode passes it on model calls (core/src/aisdk.ts), not on
 * MCP: the remote MCP transport (core/src/mcp/client.ts) uses `McpOAuth.loggedFetch`, built on the
 * plain global `fetch`. So a call to a remote MCP server (the Workflowy daemon) that is silent for
 * longer fails with "The operation timed out." and its reply is lost.
 *
 * THE FIX. mcp/oauth.ts takes `const base = fetch` when the module is first evaluated, and every
 * importer loads it with a dynamic `import("./oauth.js")` at the first remote MCP connect, which
 * comes after plugin setup. So the wrapper installed here on `globalThis.fetch` is the fetch MCP
 * uses. Verified live (scripts/oc_mcp_silence_test.py): a remote MCP request silent
 * for 600 s succeeded with this plugin and failed at 366 s without it. The wrapper adds
 * `timeout: false` ONLY when:
 *   (a) the request is MCP traffic: its URL is the `url` of a `type: "remote"` MCP server
 *       (collected through the mcp domain), OR it carries the `mcp-protocol-version` header the
 *       MCP spec requires on every request after `initialize`; and
 *   (b) the caller did not set a `timeout` of its own.
 * Everything else (provider calls, webfetch, OAuth) passes through untouched. A server's
 * `timeout.execution` (config/opencode.json, 1 h) still bounds a call to a dead server: it is
 * the SDK's request timer, independent of fetch.
 *
 * The wrapper is installed once per process (a Symbol.for key on globalThis); a second plugin
 * instance (another location) only adds its URLs. This file also owns Workflowy invocation identity:
 * execute.before changes the input core executes; the fetch seam learns initialize capabilities and
 * retries only not-sent requests or lookups of an already-keyed invocation. execute.after keeps an
 * unresolved key for an identical model re-issue when core cannot finish transport recovery.
 * A hot reload over the earlier timeout-only wrapper extends its state without replacing the
 * callable core already captured; that transport stays unkeyed until a normal OpenCode restart.
 */

const STATE_KEY = Symbol.for("opencode-companion.mcp-fetch-timeout")

interface WrapperState {
  urls: Set<string> // normalized origin+pathname of every remote MCP server
  original: typeof fetch
  hits: number // requests that got timeout:false (for probes)
  workflowy: Set<string>
  capabilities: Map<string, boolean>
  invocations: Map<string, Invocation>
  invocationTransport: boolean // the installed/captured wrapper implements Workflowy recovery
}

interface Invocation {
  key: string
  input: any
  match: string
  intent: "invoke" | "recover"
  keyed: boolean
  bindings: number
  unresolved: boolean
  resolved: boolean
  replySeen: boolean
  deliveredErrors: Set<string> // Immutable terminal reply evidence; overlapping sends never clear a sibling's evidence.
}

const INVOCATION_META = "workflowy-nexus/invocation"
const FAMILY_TOOL = /^workflowy_(anchor|beacon|glimpse|lightning_rod|node|slice_group|system|tag)$/

function object(value: any): value is Record<string, any> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
}

function paramsObject(value: any): Record<string, any> | undefined {
  if (object(value)) return value
  if (typeof value === "string") {
    try { const parsed = JSON.parse(value); if (object(parsed)) return parsed } catch {}
  }
}

/** Splice string params rather than round-tripping their numbers or whitespace. */
function withInvocation(input: any, invocation: Invocation): any {
  const carrier = { protocol: 1, invocation_id: invocation.key, intent: invocation.intent }
  if (typeof input.params === "string") {
    const at = input.params.lastIndexOf("}")
    const separator = Object.keys(paramsObject(input.params) ?? {}).length ? "," : ""
    return { ...input, params: input.params.slice(0, at) + separator + '"_nexus":' + JSON.stringify(carrier) + input.params.slice(at) }
  }
  return { ...input, params: { ...input.params, _nexus: carrier } }
}

function callIdentity(event: any): string {
  return JSON.stringify([event.sessionID, event.messageID, event.id])
}

function capabilityKey(url: string, headers: Headers): string {
  return JSON.stringify([url, headers.get("mcp-session-id") ?? ""])
}

function toolError(result: any): any {
  if (!result?.isError) return
  if (object(result?.structuredContent?.error)) return result.structuredContent.error
  for (const part of result.content ?? []) {
    if (part.type !== "text") continue
    try { const value = JSON.parse(part.text); if (object(value?.error)) return value.error } catch {}
  }
}

/** Read only to the matching RPC reply. A priming/progress event is not an answer. */
async function rpcReply(response: Response, id: any): Promise<any> {
  const reader = response.body?.getReader()
  if (!reader) return
  const decoder = new TextDecoder()
  const sse = response.headers.get("content-type")?.includes("text/event-stream")
  let pending = ""
  const match = (text: string) => {
    try {
      const value = JSON.parse(text)
      if (value.id === id && ("result" in value || "error" in value)) return value
    } catch {}
  }
  try {
    for (;;) {
      const { value, done } = await reader.read()
      pending += decoder.decode(value, { stream: !done })
      if (sse) {
        for (;;) {
          const boundary = /\r?\n\r?\n/.exec(pending)
          if (!boundary) break
          const frame = pending.slice(0, boundary.index)
          pending = pending.slice(boundary.index + boundary[0].length)
          const reply = match(frame.split(/\r?\n/).filter((line) => line.startsWith("data:"))
            .map((line) => line.slice(5).trimStart()).join("\n"))
          if (reply) return reply
        }
      }
      if (done) return match(pending.startsWith("data:") ? pending.slice(5).trim() : pending)
    }
  } finally {
    // A tee's cancellation waits for its other branch. Do not await it: the SDK reads that branch next.
    void reader.cancel().catch(() => {})
  }
}

function pause(seconds: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(signal?.reason ?? new Error("Aborted")) }
    const timer = setTimeout(() => { signal?.removeEventListener("abort", abort); resolve() }, seconds * 1000)
    if (signal?.aborted) abort()
    else signal?.addEventListener("abort", abort, { once: true })
  })
}

function refusedConnection(error: any): boolean {
  // A reset, timeout or generic TypeError is NOT no-send evidence.
  return [error?.code, error?.cause?.code].some((code) => code === "ECONNREFUSED" || code === "ConnectionRefused")
}

function unknownReply(id: any, invocation: Invocation): Response {
  const body = { success: false, error: {
    code: "upstream_outcome_unknown", message: "The current daemon cannot recover this keyed invocation.",
    retryable: false, outcome: "unknown", invocation_id: invocation.key, recovery: "read_back_before_retry",
  } }
  invocation.replySeen = true
  invocation.deliveredErrors.add(JSON.stringify(body))
  return Response.json({ jsonrpc: "2.0", id, result: {
    isError: true, structuredContent: body, content: [{ type: "text", text: JSON.stringify(body) }],
  } })
}

// @beacon[
//   id=oc-workflowy@workflowyFetch,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Learns per-session capability and recovers keyed sends without starting missing work; terminal reply evidence accumulates per logical key until hook delivery while live bindings retain transport lookup. Caller abort and timeout stay unchanged.,
// ]
async function workflowyFetch(state: WrapperState, input: any, init: any, url: string): Promise<Response> {
  let frame: any
  try { if (typeof init?.body === "string") frame = JSON.parse(init.body) } catch {}
  if (!frame) return state.original(input, init)
  const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined))
  if (frame.method === "initialize") {
    const response = await state.original(input, init)
    if (response.ok) {
      const reply = await rpcReply(response.clone(), frame.id)
      const sessionHeaders = new Headers()
      const session = response.headers.get("mcp-session-id")
      if (session) sessionHeaders.set("mcp-session-id", session)
      state.capabilities.set(capabilityKey(url, sessionHeaders), reply?.result?._meta?.[INVOCATION_META]?.protocol === 1)
    }
    return response
  }
  if (frame.method !== "tools/call") return state.original(input, init)
  const key = paramsObject(frame.params?.arguments?.params)?._nexus?.invocation_id
  const invocation = state.invocations.get(key)
  if (!invocation) return state.original(input, init)
  const scope = capabilityKey(url, headers)
  for (;;) {
    init?.signal?.throwIfAborted()
    const capable = state.capabilities.get(scope) === true
    // A fresh call to an old daemon is unkeyed. A possibly executed call must never become a fresh unkeyed write.
    if (!capable && invocation.keyed && invocation.intent === "recover") return unknownReply(frame.id, invocation)
    const args = capable ? withInvocation(invocation.input, invocation) : invocation.input
    const body = JSON.stringify({ ...frame, params: { ...frame.params, arguments: args } })
    if (capable) invocation.keyed = true
    let response: Response
    let mayHaveRun = true
    try {
      response = await state.original(input, { ...init, body })
      // The SDK/core owns session replacement. A 404 refuses THIS attempt, never a previous ambiguous send.
      if (!response.ok) {
        if (response.status !== 404) invocation.intent = "recover"
        return response
      }
      const reply = await rpcReply(response.clone(), frame.id)
      if (!reply) throw new Error("Workflowy response stream ended before its RPC reply")
      const error = toolError(reply.result)
      if (error?.code === "restarting" && error.outcome === "not_sent") {
        mayHaveRun = false
        void response.body?.cancel().catch(() => {})
        await pause(error.retry_after > 0 ? error.retry_after : 1, init?.signal)
        continue
      }
      if (capable && error?.code === "forbidden_parameter" && JSON.stringify(error).includes("_nexus")) {
        mayHaveRun = false
        state.capabilities.set(scope, false)
        void response.body?.cancel().catch(() => {})
        if (invocation.intent === "invoke") invocation.keyed = false
        continue
      }
      invocation.replySeen = true
      if (reply.result?.isError) invocation.deliveredErrors.add(
        (reply.result.content ?? []).filter((part: any) => part.type === "text")
          .map((part: any) => part.text).join("\n").trim() || "MCP tool returned an error")
      return response
    } catch (error) {
      if (init?.signal?.aborted) {
        if (capable && mayHaveRun && !refusedConnection(error)) invocation.intent = "recover"
        throw error
      }
      if (!refusedConnection(error)) {
        if (!capable) throw error // unkeyed work may have run; no blind resend
        invocation.intent = "recover"
      }
      await pause(1, init?.signal)
    }
  }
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

function requestUrl(input: unknown): string | undefined {
  if (typeof input === "string") return input
  if (input instanceof URL) return input.href
  if (input && typeof (input as Request).url === "string") return (input as Request).url
  return undefined
}

function hasMcpHeader(input: unknown, init: RequestInit | undefined): boolean {
  const probe = (headers: unknown) => {
    if (!headers) return false
    try {
      return new Headers(headers as HeadersInit).has("mcp-protocol-version")
    } catch {
      return false
    }
  }
  return probe(init?.headers) || (input instanceof Request && probe(input.headers))
}

// @beacon[
//   id=oc-workflowy@install,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Installs one fetch owner or extends its retained state on reload; a captured timeout-only legacy wrapper stays usable unkeyed until the normal process restart.,
// ]
function install(): WrapperState {
  const g = globalThis as any
  if (g[STATE_KEY]) {
    const state = g[STATE_KEY]
    // Older timeout-only closures captured `original` directly. Replacing global
    // fetch cannot upgrade the callable MCP core already holds. Preserve it and
    // do not inject keys it cannot capability-filter or recover.
    const invocationTransport = state.workflowy instanceof Set && state.capabilities instanceof Map && state.invocations instanceof Map
    state.workflowy ??= new Set()
    state.capabilities ??= new Map()
    state.invocations ??= new Map()
    state.invocationTransport ??= invocationTransport
    return state as WrapperState
  }
  const original: typeof fetch = g.fetch
  const state: WrapperState = {
    urls: new Set(), original, hits: 0, workflowy: new Set(), capabilities: new Map(), invocations: new Map(), invocationTransport: true,
  }

  const wrapped = function (input: any, init?: any) {
    const key = normalize(requestUrl(input) ?? "")
    if (init?.timeout === undefined) {
      if ((key && state.urls.has(key)) || hasMcpHeader(input, init)) {
        state.hits++
        init = { ...init, timeout: false }
      }
    }
    if (key && state.workflowy.has(key)) return workflowyFetch(state, input, init, requestUrl(input)!)
    return original(input, init)
  } as typeof fetch
  // Keep Bun's extras (fetch.preconnect) reachable through the wrapper.
  for (const key of Object.keys(original)) (wrapped as any)[key] = (original as any)[key]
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
//   comment=Preserves timeout:false and unresolved logical-key adoption across overlapping hook bindings; only conclusive hook delivery ends adoption and sibling cleanup cannot resurrect or evict a live key. Captured legacy wrappers still require process replacement.,
// ]
const McpFetchTimeoutPlugin = {
  id: "opencode-companion.mcp-fetch-timeout",
  async setup(ctx: any) {
    const state = install()
    const active = new Map<string, Invocation>()
    const pending = new Map<string, Invocation[]>()
    await ctx.tool.hook("execute.before", (event: any) => {
      if (!state.invocationTransport) return
      if (!FAMILY_TOOL.test(event.tool) || !object(event.input)) return
      if (event.input.params !== undefined && !paramsObject(event.input.params)) return
      const identity = callIdentity(event)
      let invocation = active.get(identity)
      if (!invocation) {
        const match = JSON.stringify([event.sessionID, event.tool, event.input])
        // Adoption is a property of unresolved K, not a consumable slot for one retry.
        const previous = pending.get(match)?.find((candidate) => !candidate.resolved)
        invocation = previous ?? {
          key: "nxi1-" + crypto.randomUUID(), input: event.input, match, intent: "invoke",
          keyed: false, bindings: 0, unresolved: false, resolved: false, replySeen: false, deliveredErrors: new Set(),
        }
        invocation.bindings++
        active.set(identity, invocation)
        state.invocations.set(invocation.key, invocation)
      }
      event.input = withInvocation(invocation.input, invocation)
    })
    await ctx.tool.hook("execute.after", (event: any) => {
      const identity = callIdentity(event)
      const invocation = active.get(identity)
      if (!invocation) return
      active.delete(identity)
      invocation.bindings--
      // The after-hook is THIS binding's delivery witness. Fetch replies alone cannot prove SDK delivery.
      // Error evidence is additive under K: there is no last-writer answered/errorText for a sibling to reset.
      const deliveredError = invocation.deliveredErrors.has(event.error?.message)
      if (event.status === "error" && invocation.keyed && !deliveredError && !invocation.resolved) {
        // Even a reply observed here can be lost when core closes a sibling before the SDK consumes it.
        if (invocation.replySeen) invocation.intent = "recover"
        invocation.unresolved = true
        // `invoke` survives a refused 404; an ambiguous send already made intent sticky `recover`.
        const queue = pending.get(invocation.match) ?? []
        if (!queue.includes(invocation)) queue.push(invocation)
        pending.set(invocation.match, queue)
      } else {
        // Conclusive delivery closes the lineage, even if a stale sibling later reports ambiguity.
        invocation.resolved = true
        invocation.unresolved = false
        const queue = (pending.get(invocation.match) ?? []).filter((candidate) => candidate !== invocation)
        if (queue.length) pending.set(invocation.match, queue)
        else pending.delete(invocation.match)
      }
      if (!invocation.bindings && !invocation.unresolved) state.invocations.delete(invocation.key)
    })
    // A transform is replayed on every reload; adding to a Set keeps it idempotent.
    await ctx.mcp.transform((editor: any) => {
      for (const [name, server] of editor.list()) {
        if (server?.type === "remote" && typeof server.url === "string") {
          const key = normalize(server.url)
          if (key) {
            state.urls.add(key)
            if (name === "workflowy") state.workflowy.add(key)
          }
        }
      }
    })
  },
}

export default McpFetchTimeoutPlugin
