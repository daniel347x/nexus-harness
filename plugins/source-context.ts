/**
 * source-context.ts — bound published-source identity and path helpers for companion plugins.
 *
 * Reads ../.published-source.json relative to import.meta.url once at module load and refuses
 * loudly on missing, unreadable, or malformed manifests (zero fallback to PARENT_ROOT or Git).
 */
import { readFileSync, realpathSync } from "node:fs"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

export interface SourceIdentity {
  schema: number
  repository: string
  remote: string
  branch: string
  commit: string | null
  tree: string | null
  root: string
  checkout: string
  mode: "published" | "checkout_local"
}

const HEX40 = /^[0-9a-f]{40}$/
const PLUGIN_DIR = realpathSync(dirname(fileURLToPath(import.meta.url)))
const PARENT_ROOT = realpathSync(resolve(PLUGIN_DIR, ".."))

// @beacon[
//   id=opc-plugin@loadSourceIdentity,
//   slice_labels=opc-opencode-sessions,opc-runtime-code,
//   kind=ast,
//   comment=Reads and validates ../.published-source.json once at module load with zero fallback to PARENT_ROOT: mode='published' requires 40-hex commit/tree, mode='checkout_local' accepts paired null or paired 40-hex; throws loudly on missing, unreadable, malformed, or root-mismatched manifests.,
// ]
export function loadSourceIdentity(
  manifestPath: string = join(PARENT_ROOT, ".published-source.json"),
  expectedRoot: string = PARENT_ROOT,
): SourceIdentity {
  let raw: string
  try {
    raw = readFileSync(manifestPath, "utf8")
  } catch (error: any) {
    throw new Error(
      `source-context: cannot read published-source manifest ${manifestPath}: ${error?.code || error?.message || String(error)}`,
      { cause: error },
    )
  }
  let data: any
  try {
    data = JSON.parse(raw)
  } catch (error: any) {
    throw new Error(
      `source-context: malformed JSON in published-source manifest ${manifestPath}: ${error?.message || String(error)}`,
      { cause: error },
    )
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error(`source-context: manifest ${manifestPath} must be a JSON object`)
  }
  if (data.schema !== 1) {
    throw new Error(`source-context: manifest ${manifestPath} schema must be 1, got ${JSON.stringify(data.schema)}`)
  }
  if (data.remote !== "origin" || data.branch !== "main") {
    throw new Error(
      `source-context: manifest ${manifestPath} must declare remote="origin" and branch="main", got remote=${JSON.stringify(data.remote)} branch=${JSON.stringify(data.branch)}`,
    )
  }
  if (typeof data.repository !== "string" || !data.repository) {
    throw new Error(`source-context: manifest ${manifestPath} repository must be a non-empty string`)
  }
  const mode: "published" | "checkout_local" = data.mode === undefined ? "published" : data.mode
  if (mode !== "published" && mode !== "checkout_local") {
    throw new Error(`source-context: manifest ${manifestPath} mode must be "published" or "checkout_local", got ${JSON.stringify(mode)}`)
  }
  if (mode === "published") {
    if (typeof data.commit !== "string" || !HEX40.test(data.commit)) {
      throw new Error(`source-context: manifest ${manifestPath} commit must be a 40-hex SHA`)
    }
    if (typeof data.tree !== "string" || !HEX40.test(data.tree)) {
      throw new Error(`source-context: manifest ${manifestPath} tree must be a 40-hex SHA`)
    }
  } else {
    const bothNull = data.commit === null && data.tree === null
    const bothHex =
      typeof data.commit === "string" &&
      HEX40.test(data.commit) &&
      typeof data.tree === "string" &&
      HEX40.test(data.tree)
    if (!bothNull && !bothHex) {
      throw new Error(
        `source-context: manifest ${manifestPath} checkout_local commit and tree must both be null or both be 40-hex SHAs`,
      )
    }
  }
  if (typeof data.root !== "string" || !data.root) {
    throw new Error(`source-context: manifest ${manifestPath} root must be a non-empty string`)
  }
  if (typeof data.checkout !== "string" || !data.checkout) {
    throw new Error(`source-context: manifest ${manifestPath} checkout must be a non-empty string`)
  }
  const resolvedDataRoot = realpathSync(data.root)
  const resolvedExpectedRoot = realpathSync(expectedRoot)
  if (resolvedDataRoot !== resolvedExpectedRoot) {
    throw new Error(
      `source-context: manifest ${manifestPath} root ${resolvedDataRoot} does not match expected root ${resolvedExpectedRoot}`,
    )
  }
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
}

const IDENTITY: SourceIdentity = loadSourceIdentity()

export function pluginDir(): string {
  return PLUGIN_DIR
}

export function sourceIdentity(): SourceIdentity {
  return { ...IDENTITY }
}

export function sourceRoot(): string {
  return IDENTITY.root
}

export function stableEntry(rel: string): string {
  return rel ? join(IDENTITY.checkout, rel) : IDENTITY.checkout
}
