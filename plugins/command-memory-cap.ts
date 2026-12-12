/** Keep the engine outside the limit; put its local shell invocations in the installed shim. */
import { accessSync, constants } from "node:fs"
import { basename, join } from "node:path"

const INSTALL = "/usr/local/lib/oc-memory-cap"
const NATIVE_NAMES = new Set(["bash", "zsh", "sh", "pwsh", "powershell", "cmd"])

// @beacon[
//   id=oc-memory-cap@setupCommandMemoryCap,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Selects the installed same-dialect shim before the local shell spawn. The shell tool stamps the exact session ID after the hook. The original command and permission parser dialect are unchanged.,
// ]
export async function setupCommandMemoryCap(ctx: any, install = INSTALL) {
  if (process.platform !== "linux" || ctx.location?.workspaceID !== undefined) return
  await ctx.shell.hook("create.before", (event: any) => {
    const original = event.shell
    const name = basename(original).toLowerCase()
    const shim = join(install, NATIVE_NAMES.has(name) ? name : "shell")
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
