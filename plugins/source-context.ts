/**
 * source-context.ts — bound published-source identity and path helpers for companion plugins.
 *
 * Reads ../.published-source.json relative to import.meta.url once at module load.
 * Never falls back to Git or a hardcoded primary-checkout path when running inside a bound snapshot.
 */
import { readFileSync, realpathSync } from "node:fs"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

export interface SourceIdentity {
  schema: number
  repository: string
  remote: string
  branch: string
  commit: string
  tree: string
  root: string
  checkout: string
  mode: "published" | "checkout_local"
}

const HEX40 = /^[0-9a-f]{40}$/

function resolveReal(target: string): string {
  try {
    return realpathSync(target)
  } catch {
    return resolve(target)
  }
}

const PLUGIN_DIR = resolveReal(dirname(fileURLToPath(import.meta.url)))
const PARENT_ROOT = resolveReal(resolve(PLUGIN_DIR, ".."))

function loadIdentity(): SourceIdentity | null {
  const manifestPath = join(PARENT_ROOT, ".published-source.json")
  try {
    const data = JSON.parse(readFileSync(manifestPath, "utf8"))
    if (!data || typeof data !== "object" || Array.isArray(data)) return null
    if (data.schema !== 1 || data.remote !== "origin" || data.branch !== "main") return null
    if (typeof data.repository !== "string" || !data.repository) return null
    if (typeof data.commit !== "string" || !HEX40.test(data.commit)) return null
    if (typeof data.tree !== "string" || !HEX40.test(data.tree)) return null
    if (typeof data.root !== "string" || !data.root) return null
    if (typeof data.checkout !== "string" || !data.checkout) return null
    if (resolveReal(data.root) !== PARENT_ROOT) return null
    const mode: "published" | "checkout_local" =
      data.mode === undefined ? "published" : data.mode
    if (mode !== "published" && mode !== "checkout_local") return null
    return {
      schema: 1,
      repository: data.repository,
      remote: data.remote,
      branch: data.branch,
      commit: data.commit,
      tree: data.tree,
      root: data.root,
      checkout: data.checkout,
      mode,
    }
  } catch {
    return null
  }
}

const IDENTITY: SourceIdentity | null = loadIdentity()

export function pluginDir(): string {
  return PLUGIN_DIR
}

export function sourceIdentity(): SourceIdentity | null {
  return IDENTITY ? { ...IDENTITY } : null
}

export function sourceRoot(): string {
  return IDENTITY ? IDENTITY.root : PARENT_ROOT
}

export function stableEntry(rel: string): string {
  const base = IDENTITY ? IDENTITY.checkout : sourceRoot()
  return rel ? join(base, rel) : base
}
