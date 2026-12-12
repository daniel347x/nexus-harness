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
 * The source root is plugins/source-context.ts's sourceRoot(): the bound published snapshot when there is one, the
 * checkout containing this file otherwise.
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
//   slice_labels=opc-basic,opc-proxy-plugins,opc-runtime-code,
//   kind=ast,
//   comment=The one fail-closed config reader every plugin loader uses: reads config/<file> under the bound source root, throws CompanionSchemaError on a missing file, corrupt JSON, a non-object or a wrong schema id, caches per (root, file), then applies the loader's own deeper shape check and returns the typed object.,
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

// ------------------------------------------------------------------------------------ allocator providers

export interface AllocatorProvider extends Record<string, any> {
  billing_identity?: boolean
  call_provider?: string
}

export interface AllocatorProviders extends Record<string, any> {
  schema: string
  providers: Record<string, AllocatorProvider>
  billedProviders?: () => string[]
}

/** The providers whose subscription is billed through the allocator (billing_identity) on the provider they call. */
export function billedProviders(): string[] {
  const data = loadAllocatorProviders()
  return Object.values(data.providers)
    .filter((row) => row && row.billing_identity && row.call_provider)
    .map((row) => row.call_provider as string)
}

/** config/allocator-providers.json ("allocator-providers/2"), with `billedProviders()` attached for one-line reads. */
export function loadAllocatorProviders(): AllocatorProviders {
  const data = loadSchema<AllocatorProviders>("allocator-providers.json", "allocator-providers/2", "schema", (d, p) => {
    requireObject(d, "providers", p)
  })
  if (typeof data.billedProviders !== "function") {
    Object.defineProperty(data, "billedProviders", { value: () => billedProviders(), enumerable: false })
  }
  return data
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
    requireStringArray(d, "proxy_hosts", p)
    if (typeof d.proxy_port !== "number" || !Number.isInteger(d.proxy_port) || d.proxy_port <= 0) {
      throw new CompanionSchemaError(`${p}: proxy_port must be a positive whole port number`)
    }
    requireObject(d, "default_upstream", p)
    requireObject(d, "retry_defaults", p)
  })
}

/** Whether `url` points at this proxy: its scheme, one of its hosts and its port (the env override wins, as the tap). */
export function isProxyUrl(url: unknown): boolean {
  if (typeof url !== "string" || !url) return false
  const routes = loadTransportRoutes()
  let target: URL
  let configured: URL
  try {
    target = new URL(url)
    configured = new URL(
      process.env.OPENCODE_PROBE_PROXY_URL || process.env.OC_PROXY_URL ||
        `http://127.0.0.1:${process.env.OC_PROXY_PORT || String(routes.proxy_port)}`,
    )
  } catch {
    return false
  }
  if (target.protocol !== "http:") return false
  const hosts = [...(routes.proxy_hosts || []), "::1"]
  const host = target.hostname || ""
  if (!hosts.includes(host) && !hosts.includes(host.replace(/^\[|\]$/g, ""))) return false
  const port = target.port || "80"
  return port === configured.port || (target.port === "" && Number(configured.port) === 80)
}

// ------------------------------------------------------------------------------------ proxy wire contract

export interface ProxyWireContract extends Record<string, any> {
  schema: string
  lifetime_class_header: string
  legacy_strip_headers: string[]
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
    requireString(d, "lifetime_class_header", p)
    requireStringArray(d, "legacy_strip_headers", p)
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
  })
}

// ------------------------------------------------------------------------------------ session metadata

export interface SessionMetadataSchema extends Record<string, any> {
  schema: string
  lifetime_classes: string[]
  unstamped_agent_lifetime_class: Record<string, string>
  retired_conductor_mutating_verbs: Record<string, string[]>
  program_handle_pattern: string
}

/** config/session_metadata.schema.json ("session-metadata/1"): lifetime classes, unstamped agents, mutating verbs. */
export function loadSessionMetadataSchema(): SessionMetadataSchema {
  return loadSchema<SessionMetadataSchema>("session_metadata.schema.json", "session-metadata/1", "schema", (d, p) => {
    requireStringArray(d, "lifetime_classes", p)
    requireObject(d, "unstamped_agent_lifetime_class", p)
    const verbs = requireObject(d, "retired_conductor_mutating_verbs", p)
    for (const family of Object.keys(verbs)) requireStringArray(verbs, family, p)
    requireString(d, "program_handle_pattern", p)
  })
}

// ------------------------------------------------------------------------------------ stamp rows

/** config/stamp_rows.json ("schema_version": 1): read lazily, because only the accounts piece ships the file. */
export function loadStampRows<T = Record<string, any>>(): T {
  return loadSchema<T>("stamp_rows.json", 1, "schema_version")
}

// ------------------------------------------------------------------------------------ context profiles

export interface ContextProfiles extends Record<string, any> {
  schema: string
  profiles: Array<Record<string, any> & { name: string; match: string }>
}

/** config/context_profiles.json ("context-profiles/1"): the window and threshold rows context_status reports. */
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
