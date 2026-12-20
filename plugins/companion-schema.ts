/**
 * companion-schema.ts — the ONE zero-dependency reader for the companion JSON config contracts.
 *
 * Every loader reads a commit-pinned file under config/, checks its `schema` (or `schema_version`) and returns the
 * parsed object, so no plugin, script or probe carries a second copy of a value that config already owns. A missing
 * file, corrupt JSON or a wrong schema throws CompanionSchemaError: fail-closed, never a silent default.
 *
 * Bun and Node v24 both run this file as-is (native TypeScript type stripping), so it imports node:fs and node:path
 * only: no npm dependency, no build step. It is a library, not a plugin — plugins/index.ts never registers it.
 *
 * The source root is plugins/source-context.ts's sourceRoot(): the bound published snapshot manifest.
 */
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { sourceRoot } from "./source-context.ts"

/** Fail-closed config error: a contract this code needs is missing, unreadable, corrupt or the wrong schema. */
export class CompanionSchemaError extends Error {
  constructor(message: string) {
    super(message)
    this.name = "CompanionSchemaError"
  }
}

const SCHEMA_CACHE = new Map<string, unknown>()

/** Drop every cached config object, so the next loader call re-reads disk (tests and config probes). */
export function resetSchemaCache(): void {
  SCHEMA_CACHE.clear()
}

/**
 * Read one config/<file> and return it typed, verifying `data[schemaKey] === expectedSchema`.
 *
 * The result is cached per (source root, file). `validate` may throw CompanionSchemaError for a deeper shape the
 * schema id alone cannot express.
 */
// @beacon[
//   id=companion-schema@loadSchema,
//   slice_labels=opc-basic,opc-proxy-plugins,opc-runtime-code,opc-opencode-sessions,
//   kind=ast,
//   comment=The one fail-closed config reader every plugin loader uses: reads config/<file> under the bound source root, throws CompanionSchemaError on a missing file, corrupt JSON, a non-object or a wrong schema id, caches per (root, file), then applies the loader's own deeper shape check and returns the typed object; carries zero ambient proxy overrides and zero silent catches.,
// ]
export function loadSchema<T>(
  file: string,
  expectedSchema: string | number,
  schemaKey: "schema" | "schema_version" = "schema",
  validate?: (data: any, path: string) => void,
): T {
  const path = join(sourceRoot(), "config", file)
  const key = `${sourceRoot()}::${file}`
  const cached = SCHEMA_CACHE.get(key)
  if (cached !== undefined) return cached as T
  let raw: string
  try {
    raw = readFileSync(path, "utf8")
  } catch (err: any) {
    throw new CompanionSchemaError(`${path}: cannot read config (${err?.code || err?.message || String(err)})`)
  }
  let data: any
  try {
    data = JSON.parse(raw)
  } catch (err: any) {
    throw new CompanionSchemaError(`${path}: not JSON (${err?.message || String(err)})`)
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new CompanionSchemaError(`${path}: must be a JSON object`)
  }
  if (data[schemaKey] !== expectedSchema) {
    throw new CompanionSchemaError(
      `${path}: ${schemaKey} must be ${JSON.stringify(expectedSchema)}, not ${JSON.stringify(data[schemaKey])}`,
    )
  }
  if (validate) validate(data, path)
  SCHEMA_CACHE.set(key, data)
  return data as T
}

function requireObject(data: any, key: string, path: string): Record<string, any> {
  const value = data[key]
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new CompanionSchemaError(`${path}: ${key} must be an object`)
  }
  return value
}

function requireString(data: any, key: string, path: string): string {
  const value = data[key]
  if (typeof value !== "string" || !value) throw new CompanionSchemaError(`${path}: ${key} must be a non-empty string`)
  return value
}

function requireStringArray(data: any, key: string, path: string): string[] {
  const value = data[key]
  if (!Array.isArray(value) || !value.length || !value.every((item) => typeof item === "string" && item)) {
    throw new CompanionSchemaError(`${path}: ${key} must be a non-empty list of strings`)
  }
  return value as string[]
}

function optionalStringArray(data: any, key: string, path: string): string[] {
  const value = data[key]
  if (value === undefined) return []
  if (!Array.isArray(value) || !value.every((item) => typeof item === "string" && item)) {
    throw new CompanionSchemaError(`${path}: ${key} must be a list of strings`)
  }
  return value as string[]
}

// ------------------------------------------------------------------------------------ allocator providers

export interface AllocatorProvider extends Record<string, any> {
  call_provider?: string
}

export interface AllocatorProviders extends Record<string, any> {
  schema: string
  providers: Record<string, AllocatorProvider>
}

/** config/allocator-providers.json ("allocator-providers/2"). */
export function loadAllocatorProviders(): AllocatorProviders {
  return loadSchema<AllocatorProviders>("allocator-providers.json", "allocator-providers/2", "schema", (d, p) => {
    requireObject(d, "providers", p)
  })
}

// ------------------------------------------------------------------------------------ transport routes

export interface TransportRouteRow extends Record<string, any> {
  route_id: string
  provider_id: string
  upstream_base: string
  direct_on_purpose: boolean
  direct_reason?: string | null
  max_retries?: number | null
  retry_budget_s?: number | null
  proxy_refusal_mode?: string | null
}

export interface TransportRoutes extends Record<string, any> {
  schema: string
  proxy_origin: string
  proxy_hosts: string[]
  proxy_port: number
  default_timeout_ms: number
  default_upstream: { route_id: string; provider_id: string; upstream_base: string }
  retry_defaults: Record<string, any>
  routes: TransportRouteRow[]
}

/** config/transport_routes.json ("transport-routes/1"): the one table of proxy prefixes, upstreams and budgets. */
export function loadTransportRoutes(): TransportRoutes {
  return loadSchema<TransportRoutes>("transport_routes.json", "transport-routes/1", "schema", (d, p) => {
    if (!Array.isArray(d.routes) || !d.routes.length) throw new CompanionSchemaError(`${p}: routes must be a non-empty list`)
    const origin = requireString(d, "proxy_origin", p)
    try {
      new URL(origin)
    } catch (err: any) {
      throw new CompanionSchemaError(`${p}: proxy_origin is not a valid URL (${err?.message || String(err)})`)
    }
    requireStringArray(d, "proxy_hosts", p)
    if (typeof d.proxy_port !== "number" || !Number.isInteger(d.proxy_port) || d.proxy_port <= 0) {
      throw new CompanionSchemaError(`${p}: proxy_port must be a positive whole port number`)
    }
    requireObject(d, "default_upstream", p)
    requireObject(d, "retry_defaults", p)
  })
}

/** Whether `url` points at the configured local payload proxy: scheme, configured host, and configured port only. */
export function isProxyUrl(url: unknown): boolean {
  if (typeof url !== "string" || !url) return false
  const routes = loadTransportRoutes()
  const target = new URL(url)
  const configured = new URL(routes.proxy_origin)
  if (target.protocol !== "http:") return false
  const hosts = [...(routes.proxy_hosts || []), "::1"]
  const host = target.hostname || ""
  if (!hosts.includes(host) && !hosts.includes(host.replace(/^\[|\]$/g, ""))) return false
  const port = target.port || "80"
  const configuredPort = configured.port || String(routes.proxy_port)
  return port === configuredPort || (target.port === "" && Number(configuredPort) === 80)
}

// ------------------------------------------------------------------------------------ proxy wire contract

export interface ProxyWireContract extends Record<string, any> {
  schema: string
  agent_header?: string
  legacy_strip_headers?: string[]
  private_header_prefixes: string[]
  anthropic_cache_ttl: { default: string; valid_ttls: string[]; overrides: Record<string, string> }
  observe: {
    schema_version: string
    headers: string[]
    kinds: string[]
    native_states: string[]
    native_state_fallback: string
    route_id: string
    path_prefix: string
  }
}

/** config/proxy_wire_contract.json ("proxy-wire-contract/1"): the private headers, TTL dispatch and observe wire. */
export function loadProxyWireContract(): ProxyWireContract {
  return loadSchema<ProxyWireContract>("proxy_wire_contract.json", "proxy-wire-contract/1", "schema", (d, p) => {
    optionalStringArray(d, "legacy_strip_headers", p)
    requireStringArray(d, "private_header_prefixes", p)
    const ttl = requireObject(d, "anthropic_cache_ttl", p)
    requireString(ttl, "default", p)
    requireStringArray(ttl, "valid_ttls", p)
    requireObject(ttl, "overrides", p)
    const observe = requireObject(d, "observe", p)
    if (String(observe.schema_version) !== "2") {
      throw new CompanionSchemaError(`${p}: observe.schema_version must be "2", not ${JSON.stringify(observe.schema_version)}`)
    }
    requireStringArray(observe, "headers", p)
    requireStringArray(observe, "kinds", p)
    requireStringArray(observe, "native_states", p)
    requireString(observe, "route_id", p)
    requireString(observe, "path_prefix", p)
  })
}

// ------------------------------------------------------------------------------------ context profiles

export interface ContextProfiles extends Record<string, any> {
  schema: string
  profiles: Array<Record<string, any> & { name: string; match: string }>
}

// @beacon[
//   id=opc-context@loadContextProfiles,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Load bound-root context-profiles/1 through the shared schema cache and validate non-empty object rows with name and match strings and the optional refuse as absent/null or a number in (0, 1]; context-status builds its module-load target mirror from these rows and does not use their window field as its denominator.,
// ]
/** Load declared profile rows; the advisory plugin's mirror selects targets, not profile windows. */
export function loadContextProfiles(): ContextProfiles {
  return loadSchema<ContextProfiles>("context_profiles.json", "context-profiles/1", "schema", (d, p) => {
    if (!Array.isArray(d.profiles) || !d.profiles.length) {
      throw new CompanionSchemaError(`${p}: profiles must be a non-empty list`)
    }
    for (const [index, row] of d.profiles.entries()) {
      if (!row || typeof row !== "object" || Array.isArray(row)) {
        throw new CompanionSchemaError(`${p}: profiles[${index}] must be an object`)
      }
      requireString(row, "name", `${p}:profiles[${index}]`)
      requireString(row, "match", `${p}:profiles[${index}]`)
      const refuse = row.refuse
      if (refuse !== undefined && refuse !== null) {
        if (typeof refuse !== "number" || !Number.isFinite(refuse) || !(refuse > 0 && refuse <= 1)) {
          throw new CompanionSchemaError(`${p}: profiles[${index}].refuse must be null or a number in (0, 1]`)
        }
      }
    }
  })
}

// ------------------------------------------------------------------------------------ lifecycle commands

export interface LifecycleCommands extends Record<string, any> {
  schema: string
  service_verbs: string[]
  opencode_service_subcommand: string
  systemctl_command: string
  shell_interpreters: string[]
  launcher_script: string
  restart_script_names: string[]
  restart_script_pattern: string
}

/** config/lifecycle_commands.json ("lifecycle-commands/1"): what the relay-leg guard refuses as a service restart. */
export function loadLifecycleCommands(): LifecycleCommands {
  return loadSchema<LifecycleCommands>("lifecycle_commands.json", "lifecycle-commands/1", "schema", (d, p) => {
    requireStringArray(d, "service_verbs", p)
    requireStringArray(d, "restart_script_names", p)
    requireString(d, "restart_script_pattern", p)
  })
}

// ------------------------------------------------------------------------------------ command memory cap

export interface CommandMemoryCap extends Record<string, any> {
  schema: string
  install_path: string
  native_names: string[]
}

/** config/command_memory_cap.json ("command-memory-cap/1"): the shim's install path and the shells it wraps. */
export function loadCommandMemoryCap(): CommandMemoryCap {
  return loadSchema<CommandMemoryCap>("command_memory_cap.json", "command-memory-cap/1", "schema", (d, p) => {
    requireString(d, "install_path", p)
    requireStringArray(d, "native_names", p)
  })
}

// ------------------------------------------------------------------------------------ models catalog

export interface ModelsCatalog extends Record<string, any> {
  schema: string
  gpt_readable_prose: { provider_id: string; families: string[]; model_ids: string[] }
}

// @beacon[
//   id=opc-schema@loadModelsCatalog,
//   slice_labels=opc-agents-prompts,opc-proxy-plugins,opc-runtime-code,
//   kind=ast,
//   comment=Loads the one models catalog through loadSchema and validates required sections and GPT prose provider families and exact ids; missing corrupt or wrong-schema config throws CompanionSchemaError with no inline match table.,
// ]
/** Read the shared models catalog; GPT membership never has a second config owner. */
export function loadModelsCatalog(): ModelsCatalog {
  return loadSchema<ModelsCatalog>("models.json", "models-catalog/1", "schema", (d, p) => {
    for (const key of ["efforts", "claude_max", "antigravity", "chatgpt_login", "refine", "read_aloud"]) {
      requireObject(d, key, p)
    }
    const prose = requireObject(d, "gpt_readable_prose", p)
    requireString(prose, "provider_id", `${p}:gpt_readable_prose`)
    requireStringArray(prose, "families", `${p}:gpt_readable_prose`)
    requireStringArray(prose, "model_ids", `${p}:gpt_readable_prose`)
  })
}

// ------------------------------------------------------------------------------------ prompt rules

export interface PromptRules extends Record<string, any> {
  schema: string
  readable_prose: { rule: string; reminder: string }
}

/**
 * config/prompt_rules.json ("prompt-rules/1"): the readable-prose rule and its reminder, and nothing else.
 * A `gpt_match` key fails closed: GPT model membership is decided by typed model/provider identity, never by a
 * pattern that a family name happens to match.
 */
export function loadPromptRules(): PromptRules {
  return loadSchema<PromptRules>("prompt_rules.json", "prompt-rules/1", "schema", (d, p) => {
    const prose = requireObject(d, "readable_prose", p)
    requireString(prose, "rule", `${p}:readable_prose`)
    requireString(prose, "reminder", `${p}:readable_prose`)
    const walk = (obj: any, prefix: string): void => {
      if (!obj || typeof obj !== "object") return
      for (const [key, value] of Object.entries(obj)) {
        const here = prefix ? `${prefix}.${key}` : key
        if (key === "gpt_match") throw new CompanionSchemaError(`${p}: forbidden key ${here} (prompt-rules owns no model match)`)
        if (Array.isArray(value)) value.forEach((item, index) => walk(item, `${here}[${index}]`))
        else walk(value, here)
      }
    }
    walk(d, "")
  })
}
