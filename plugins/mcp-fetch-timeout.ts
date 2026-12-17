/**
 * mcp-fetch-timeout.ts — Workflowy deterministic invocation key and typed-only not-sent retry.
 *
 * OpenCode 2.2+ sends MCP requests natively with `timeout: false` (`core/src/mcp/oauth.ts:62`)
 * and enforces `config/opencode.json`'s `mcp.timeout.execution` (3,600,000 ms, `core/src/mcp/client.ts:971-985`),
 * so the legacy process-wide fetch wrapper, capability learning, and input-matched adoption maps
 * are removed whole.
 *
 * What stays, each on a first-class fact:
 *   1. `execute.before` mints `nxi1-<uuid-v4-bits>` deterministically from SHA-256 of the engine's
 *      own `(sessionID, messageID, id)` call identity and injects `params._nexus = { protocol: 1,
 *      invocation_id, intent: "invoke" }` for every `workflowy_*` tool (zero maps, zero global state).
 *   2. `ctx.tool.transform` wraps every `workflowy_*` tool's `execute` in `retryNotSent`, retrying
 *      ONLY on typed `ECONNREFUSED` / `ConnectionRefused` error codes (`refusedConnection(error)`),
 *      at most ten attempts over 90 s (`NOT_SENT_DELAYS_S`), honoring `context?.signal?.aborted`.
 *      Plugin load fails loudly if `ctx.tool.transform` is absent, and editor errors propagate.
 *
 * Desk D-485 C7 activation precondition: OpenCode 2.5.1 currently flattens MCP transport failures
 * into `ToolFailure({ message })` without forwarding `error.code`/`error.cause`, and message-text
 * matching is excluded from this design. C7 does not deploy this rebuilt plugin until either
 * (1) NEXUS holds its listening socket across restarts so refused connections do not occur, or
 * (2) an OpenCode release forwards typed MCP error codes to plugins.
 */
import { createHash } from "node:crypto"

const FAMILY_TOOL = /^workflowy_(anchor|beacon|glimpse|lightning_rod|node|slice_group|system|tag)$/

// Pauses before each tool-layer retry: at most ten attempts, 90 s total (a daemon restart).
// The pauses read nothing and decide no session, message, or program state.
export const NOT_SENT_DELAYS_S = [1, 2, 4, 8, 15, 15, 15, 15, 15]

function object(value: any): value is Record<string, any> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
}

// @beacon[
//   id=oc-workflowy@invocationKey,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=The Workflowy key minted deterministically as nxi1-<uuid-v4-bits> from SHA-256 of the engine's own (sessionID, messageID, id) call identity, with zero maps or stored state.,
// ]
export function invocationKey(sessionID: string, messageID: string, id: string): string {
  if (
    typeof sessionID !== "string" ||
    !sessionID ||
    typeof messageID !== "string" ||
    !messageID ||
    typeof id !== "string" ||
    !id
  ) {
    throw new Error("opencode-companion.mcp-fetch-timeout: invocationKey requires non-empty (sessionID, messageID, id)")
  }
  const digest = createHash("sha256")
    .update(JSON.stringify([sessionID, messageID, id]))
    .digest()
  const bytes = Uint8Array.from(digest.subarray(0, 16))
  bytes[6] = (bytes[6] & 0x0f) | 0x40 // UUID v4 version nibble
  bytes[8] = (bytes[8] & 0x3f) | 0x80 // RFC 4122 variant bits
  const hex = Buffer.from(bytes).toString("hex")
  return `nxi1-${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`
}

/** Inject `params._nexus` without mutating the original object; splices string params when fresh. */
function withInvocation(input: any, invocationId: string): any {
  const carrier = { protocol: 1, invocation_id: invocationId, intent: "invoke" }
  if (input.params === undefined) {
    return { ...input, params: { _nexus: carrier } }
  }
  if (typeof input.params === "string") {
    const parsed = JSON.parse(input.params)
    if (!object(parsed)) {
      throw new Error("opencode-companion.mcp-fetch-timeout: string params must decode to a JSON object")
    }
    if ("_nexus" in parsed) {
      return { ...input, params: JSON.stringify({ ...parsed, _nexus: carrier }) }
    }
    const at = input.params.lastIndexOf("}")
    const separator = Object.keys(parsed).length ? "," : ""
    return {
      ...input,
      params: input.params.slice(0, at) + separator + '"_nexus":' + JSON.stringify(carrier) + input.params.slice(at),
    }
  }
  if (!object(input.params)) {
    throw new Error("opencode-companion.mcp-fetch-timeout: params must be an object or JSON object string")
  }
  return { ...input, params: { ...input.params, _nexus: carrier } }
}

function pause(seconds: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer)
      reject(signal?.reason ?? new Error("Aborted"))
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort)
      resolve()
    }, seconds * 1000)
    if (signal?.aborted) abort()
    else signal?.addEventListener("abort", abort, { once: true })
  })
}

export function refusedConnection(error: any): boolean {
  // Only typed OS/transport connection-refused codes prove nothing was sent.
  // A reset, timeout, message-text pattern, or generic TypeError is NOT no-send evidence.
  return [error?.code, error?.cause?.code, error?.error?.code, error?.error?.cause?.code].some(
    (code) => code === "ECONNREFUSED" || code === "ConnectionRefused",
  )
}

// @beacon[
//   id=oc-workflowy@retryNotSent,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Tool-layer Workflowy not-sent retry wrapped onto every workflowy_* execute by ctx.tool.transform: re-runs the same input (same deterministic _nexus key) ONLY on typed ECONNREFUSED/ConnectionRefused error code (at most ten attempts over 90 s, honoring context.signal.aborted); every other failure passes through unchanged. Trigger on OpenCode 2.5.1 is PENDING a first-class route (Desk D-485).,
// ]
export function retryNotSent(id: string, execute: (input: any, context: any) => Promise<any>) {
  return async (input: any, context: any) => {
    for (let attempt = 0; ; attempt++) {
      try {
        return await execute(input, context)
      } catch (error: any) {
        const delay = NOT_SENT_DELAYS_S[attempt]
        if (delay === undefined || context?.signal?.aborted || !refusedConnection(error)) throw error
        console.warn(
          `${id}: connection refused, nothing sent; retrying the same call in ${delay}s (retry ${attempt + 1} of ${NOT_SENT_DELAYS_S.length})`,
        )
        await pause(delay, context?.signal)
      }
    }
  }
}

// @beacon[
//   id=auto-beacon@McpFetchTimeoutPlugin-m5f0,
//   slice_labels=opc-basic,opc-runtime-code,
//   kind=ast,
//   comment=Injects deterministic SHA-256 Workflowy _nexus invocation keys from (sessionID, messageID, id) in execute.before and wraps workflowy_* tools with typed-only refusedConnection retryNotSent via ctx.tool.transform, failing plugin load loudly if ctx.tool.transform is absent (Desk D-485 C7 precondition).,
// ]
const McpFetchTimeoutPlugin = {
  id: "opencode-companion.mcp-fetch-timeout",
  async setup(ctx: any) {
    if (typeof ctx?.tool?.transform !== "function") {
      throw new Error(
        "opencode-companion.mcp-fetch-timeout: ctx.tool.transform is required to install Workflowy not-sent retry",
      )
    }
    await ctx.tool.hook("execute.before", (event: any) => {
      if (!FAMILY_TOOL.test(event.tool) || !object(event.input)) return
      const key = invocationKey(event.sessionID, event.messageID, event.id)
      event.input = withInvocation(event.input, key)
    })
    await ctx.tool.transform((editor: any) => {
      for (const tool of editor.list()) {
        if (FAMILY_TOOL.test(tool.id)) {
          editor.update(tool.id, (value: any) => {
            value.execute = retryNotSent(tool.id, value.execute)
          })
        }
      }
    })
  },
}

export default McpFetchTimeoutPlugin
