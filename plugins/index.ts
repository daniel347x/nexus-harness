/**
 * index.ts — native OpenCode directory plugin package entry for opencode-companion.
 *
 * Loads all twelve companion plugins in deterministic lexical order from the bound
 * commit snapshot, rolls back partial cleanups on setup failure, and registers the
 * opencode-companion.source/status RPC only after every child plugin succeeds.
 */
import AnthropicCacheRolePlugin from "./anthropic-cache-role.ts"
import BillingIdentityPlugin from "./billing-identity.ts"
import CommandMemoryCapPlugin from "./command-memory-cap.ts"
import ContextStatusPlugin from "./context-status.ts"
import DeleteGuardPlugin from "./delete-guard.ts"
import McpFetchTimeoutPlugin, { getCapturedFetchSource } from "./mcp-fetch-timeout.ts"
import OpenAIUsageTapPlugin, { getObserverSource } from "./openai-usage-tap.ts"
import ReadableProsePlugin from "./readable-prose.ts"
import RelayLegGuardPlugin from "./relay-leg-guard.ts"
import RetiredConductorGuardPlugin from "./retired-conductor-guard.ts"
import RunOnSafeguardPlugin from "./runon-safeguard.ts"
import ToolOutputStubPlugin from "./tool-output-stub.ts"
import { pluginDir, sourceIdentity } from "./source-context.ts"

const CHILD_PLUGINS = [
  AnthropicCacheRolePlugin,
  BillingIdentityPlugin,
  CommandMemoryCapPlugin,
  ContextStatusPlugin,
  DeleteGuardPlugin,
  McpFetchTimeoutPlugin,
  OpenAIUsageTapPlugin,
  ReadableProsePlugin,
  RelayLegGuardPlugin,
  RetiredConductorGuardPlugin,
  RunOnSafeguardPlugin,
  ToolOutputStubPlugin,
] as const

export const SOURCE_RPC = {
  id: "opencode-companion.source",
  methods: {
    status: {
      input: {},
      output: { type: "object", additionalProperties: true },
    },
  },
  events: {},
} as const

async function runCleanupsReverse(cleanups: Array<() => unknown | Promise<unknown>>): Promise<void> {
  let firstError: unknown = null
  for (let i = cleanups.length - 1; i >= 0; i--) {
    try {
      await cleanups[i]()
    } catch (error) {
      if (firstError === null) firstError = error
    }
  }
  if (firstError !== null) throw firstError
}

// @beacon[
//   id=opc-plugin@CompanionPluginBundle,
//   slice_labels=opc-runtime-code,opc-proxy-plugins,
//   kind=ast,
//   comment=Native OpenCode directory plugin entry loading all twelve companion plugins in deterministic order from the bound commit snapshot and registering opencode-companion.source/status RPC only after complete setup.,
// ]
const CompanionPluginBundle = {
  id: "opencode-companion.bundle",
  async setup(ctx: any) {
    const loadedAtMs = Date.now()
    const cleanups: Array<() => unknown | Promise<unknown>> = []
    const activeIds: string[] = []
    try {
      for (const child of CHILD_PLUGINS) {
        const cleanup = await child.setup(ctx)
        if (typeof cleanup === "function") cleanups.push(cleanup)
        activeIds.push(child.id)
      }
      const rpc = await ctx.rpc.register(SOURCE_RPC, {
        status: async () => ({
          schema: 1,
          companion_source: sourceIdentity(),
          plugin_dir: pluginDir(),
          plugins: [...activeIds],
          loaded_at_ms: loadedAtMs,
          pid: process.pid,
          mcp_fetch_wrapper_source: getCapturedFetchSource(),
          openai_observer: getObserverSource(),
        }),
      })
      return async () => {
        let firstError: unknown = null
        try {
          await rpc.dispose()
        } catch (error) {
          firstError = error
        }
        try {
          await runCleanupsReverse(cleanups)
        } catch (error) {
          if (firstError === null) firstError = error
        }
        if (firstError !== null) throw firstError
      }
    } catch (error) {
      try {
        await runCleanupsReverse(cleanups)
      } catch {
        /* rollback failure never masks the original setup failure */
      }
      throw error
    }
  },
}

export default CompanionPluginBundle
