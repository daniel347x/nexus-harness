/** Keep the engine outside the limit; put its local shell invocations in the installed shim. */
import { accessSync, constants } from "node:fs"
import { basename, join } from "node:path"
import { loadCommandMemoryCap } from "./companion-schema.ts"

const MEMORY_CAP = loadCommandMemoryCap()
const capNativeNames = new Set(MEMORY_CAP.native_names)

// @beacon[
//   id=oc-memory-cap@setupCommandMemoryCap,
//   slice_labels=opc-basic,opc-proxy-plugins,opc-runtime-code,
//   kind=ast,
//   comment=OpenCode shell create.before hook loading config/command_memory_cap.json (6 native_names plus hardcoded "shell" fallback vs 7 ALIASES in memory_cap_exec.py): points event.shell at the installed shim, sets OC_MEMORY_REAL_SHELL and deletes OC_MEMORY_CLAUDE_ID (OpenCode stamps OPENCODE_SESSION_ID afterwards; no Neon hook).,
// ]
export async function setupCommandMemoryCap(ctx: any, install = MEMORY_CAP.install_path) {
  if (process.platform !== "linux" || ctx.location?.workspaceID !== undefined) return
  await ctx.shell.hook("create.before", (event: any) => {
    const original = event.shell
    const name = basename(original).toLowerCase()
    const shim = join(install, capNativeNames.has(name) ? name : "shell")
    if (shim === original) return
    try {
      accessSync(shim, constants.X_OK)
    } catch {
      return // an uninstalled cap must never make the native shell unspawnable
    }
    event.env.OC_MEMORY_REAL_SHELL = original
    delete event.env.OC_MEMORY_CLAUDE_ID
    event.shell = shim
  })
}

export default { id: "opencode-companion.command-memory-cap", setup: setupCommandMemoryCap }
