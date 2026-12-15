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
//   comment=OpenCode shell create.before hook loading config/command_memory_cap.json: verifies the installed shim is executable (propagating access errors visibly with zero bare catch), points event.shell at the shim, sets OC_MEMORY_REAL_SHELL and deletes OC_MEMORY_CLAUDE_ID.,
// ]
export async function setupCommandMemoryCap(ctx: any, install = MEMORY_CAP.install_path) {
  if (process.platform !== "linux" || ctx.location?.workspaceID !== undefined) return
  await ctx.shell.hook("create.before", (event: any) => {
    const original = event.shell
    const name = basename(original).toLowerCase()
    const shim = join(install, capNativeNames.has(name) ? name : "shell")
    if (shim === original) return
    accessSync(shim, constants.X_OK)
    event.env.OC_MEMORY_REAL_SHELL = original
    delete event.env.OC_MEMORY_CLAUDE_ID
    event.shell = shim
  })
}

export default { id: "opencode-companion.command-memory-cap", setup: setupCommandMemoryCap }
