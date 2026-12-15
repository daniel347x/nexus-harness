/**
 * openai-usage-tap.ts — request metadata and public-native scalar observation only.
 *
 * Plan calls use the payload proxy's /openai/v1 route. Its existing relay is the
 * sole response reader and the off-path accounting owner of openai-usage.jsonl.
 * Writes display-only native scalar streams to fixed `~/.local/state/opencode-companion/stream-native/<nativeEpoch>/<generation>.jsonl`
 * (zero ambient env overrides; explicit parameter for unit tests only).
 * Emits only what the hook delivers or "not known" (zero hot-load ctx.session.get recovery lookup, zero silent catches).
 */
import { createHash, randomUUID } from "node:crypto"
import { appendFile, link, mkdir, open, readFile, unlink } from "node:fs/promises"
import { homedir } from "node:os"
import { join } from "node:path"
import { isProxyUrl, loadProxyWireContract, loadTransportRoutes } from "./companion-schema.ts"

const WIRE = loadProxyWireContract()
// Fail-closed at module load: an unreadable or malformed route table refuses the plugin, never a silent default.
loadTransportRoutes()
const OBSERVE = WIRE.observe
const OBSERVE_SCHEMA = String(OBSERVE.schema_version)
const OBSERVE_ROUTE_ID: string = OBSERVE.route_id
const OBSERVE_PATH_PREFIX: string = OBSERVE.path_prefix
const REQUIRED_OBSERVE_HEADERS = [
  "x-oc-observe-schema", "x-oc-observe-call-id", "x-oc-observe-native-epoch", "x-oc-observe-plugin-generation",
  "x-oc-observe-plugin-hash", "x-oc-observe-kind", "x-oc-observe-agent", "x-oc-observe-model",
  "x-oc-observe-native-state",
]
for (const name of REQUIRED_OBSERVE_HEADERS) {
  if (!OBSERVE.headers.includes(name)) throw new Error(`proxy_wire_contract.json: observe header ${name} missing`)
}

const EPOCH = Symbol.for("opencode-companion.stream-native.epoch")
const OBSERVER = Symbol.for("opencode-companion.stream-native.observer")
const globalState = globalThis as any
const nativeEpoch: string = globalState[EPOCH] ?? (globalState[EPOCH] = randomUUID())
export const DEFAULT_NATIVE_ROOT = join(homedir(), ".local", "state", "opencode-companion", "stream-native")
const EXECUTION_ENDS = new Set(["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"])
const SELECTED = new Set([
  "session.step.started", "session.step.streamed", "session.step.ended", "session.step.failed",
  "session.tool.input.started", "session.tool.called", "session.tool.success", "session.tool.failed",
  "session.reasoning.started", "session.reasoning.ended", "session.text.ended", "session.retry.scheduled",
  ...EXECUTION_ENDS,
])
// Event-only private lifecycle fence. The public RPC publisher sends this into
// the same volatile bus as native facts; it has no methods or durable event log.
const HANDOFF_RPC = {
  id: "opencode-companion.stream-native-observer",
  methods: {},
  events: {
    handoff: {
      schema: {
        type: "object",
        properties: {
          native_epoch: { type: "string" },
          plugin_generation: { type: "string" },
          boundary_id: { type: "string" },
        },
        required: ["native_epoch", "plugin_generation", "boundary_id"],
        additionalProperties: false,
      },
    },
  },
} as const
const HANDOFF_TYPE = `rpc.${HANDOFF_RPC.id}.handoff`

function scalarID(value: unknown): string | undefined {
  return typeof value === "string" && /^[\w.\-:/@#+]+$/.test(value) ? value : undefined
}

function modelRef(model: any): string | undefined {
  return scalarID(model?.providerID) && scalarID(model?.id)
    ? `${model.providerID}/${model.id}${scalarID(model.variant) ? "#" + model.variant : ""}`
    : undefined
}

function proxyRoute(baseURL: unknown): boolean {
  if (!isProxyUrl(baseURL)) return false
  const target = new URL(baseURL as string)
  const routePrefix = `/${OBSERVE_ROUTE_ID}/`
  return OBSERVE_PATH_PREFIX.startsWith(routePrefix) && (target.pathname + "/").startsWith(routePrefix)
}

/** Scalar selection is the boundary: never serialize event.data/state wholesale. */
function nativeScalars(event: any): Record<string, unknown> | undefined {
  if (!SELECTED.has(event?.type)) return
  const data = event?.data
  if (!scalarID(event.id) || !scalarID(data?.sessionID) || !Number.isFinite(event.created)) return
  const row: Record<string, unknown> = {
    type: event.type,
    event_id: event.id,
    created: event.created,
    session_id: data.sessionID,
  }
  for (const [key, value] of [
    ["assistant_message_id", data.assistantMessageID],
    ["aggregate_id", event.durable?.aggregateID],
    ["agent", data.agent],
    ["model", modelRef(data.model)],
  ]) {
    if (scalarID(value)) row[key as string] = value
  }
  if (Number.isInteger(event.durable?.seq)) row.aggregate_seq = event.durable.seq
  if (event.type.startsWith("session.tool.") && scalarID(data.id)) row.provider_call_id = data.id
  const itemID = (data.native ?? data.state)?.itemId
  if (
    ["session.reasoning.started", "session.reasoning.ended", "session.text.ended", "session.tool.called"].includes(event.type) &&
    scalarID(itemID)
  ) {
    row.item_id = itemID
  }
  const responseID = (data.native ?? data.providerState)?.responseId
  if (["session.step.ended", "session.step.failed"].includes(event.type) && scalarID(responseID)) {
    row.response_id = responseID
  }
  if (event.type === "session.retry.scheduled") {
    if (Number.isFinite(data.attempt)) row.retry_attempt = data.attempt
    if (Number.isFinite(data.at)) row.retry_at = data.at
  }
  if (event.type === "session.execution.interrupted" && ["user", "superseded", "inactivity", "shutdown"].includes(data.reason)) {
    row.interrupted_reason = data.reason
  }
  return row
}

// @beacon[
//   id=opc-stream@nativeAdmission,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Selects only scalar identity sequence attribution and native facts delivered by the event bus; zero raw event bodies and zero session recovery lookups.,
// ]
function nativeAdmission(event: any) {
  const sessionID = scalarID(event?.data?.sessionID)
  if (!sessionID) return
  const stepStarted = event.type === "session.step.started"
  return {
    eventID: scalarID(event.id),
    sessionID,
    assistantMessageID: scalarID(event.data?.assistantMessageID),
    aggregateID: scalarID(event.durable?.aggregateID),
    aggregateSeq: Number.isInteger(event.durable?.seq) ? event.durable.seq : undefined,
    stepStarted,
    openai: stepStarted && event.data?.model?.providerID === "openai",
    executionEnd: EXECUTION_ENDS.has(event.type),
    fact: nativeScalars(event),
  }
}

export interface ProcessWitnessOptions {
  procStatPath?: string
  bootIdPath?: string
  pid?: number
}

export interface ProcessWitness {
  pid: number
  pid_start: number
  boot_id: string
}

/** Capture whole OS I-9 witness (pid, pid_start, boot_id) from /proc/self/stat and boot_id; throws on failure. */
export async function captureProcessWitness(options: ProcessWitnessOptions = {}): Promise<ProcessWitness> {
  const statPath = options.procStatPath ?? "/proc/self/stat"
  const bootIdPath = options.bootIdPath ?? "/proc/sys/kernel/random/boot_id"
  const pid = options.pid ?? process.pid
  if (!Number.isInteger(pid) || pid <= 0) {
    throw new Error(`openai-usage-tap: invalid process pid ${String(pid)}`)
  }
  const [statText, bootText] = await Promise.all([readFile(statPath, "utf8"), readFile(bootIdPath, "utf8")])
  const end = statText.lastIndexOf(")")
  if (end < 0 || statText.slice(end + 1, end + 2) !== " ") {
    throw new Error(`openai-usage-tap: malformed process stat at ${statPath}`)
  }
  const fields = statText.slice(end + 2).trim().split(/\s+/)
  if (fields.length < 20) {
    throw new Error(`openai-usage-tap: incomplete process stat at ${statPath}`)
  }
  const rawStart = fields[19]
  if (!/^\d+$/.test(rawStart)) {
    throw new Error(`openai-usage-tap: non-numeric start_ticks at ${statPath}: ${rawStart}`)
  }
  const pidStart = Number(rawStart)
  if (!Number.isSafeInteger(pidStart) || pidStart < 0) {
    throw new Error(`openai-usage-tap: invalid start_ticks at ${statPath}: ${rawStart}`)
  }
  const bootId = bootText.trim()
  if (!bootId) {
    throw new Error(`openai-usage-tap: empty kernel boot_id at ${bootIdPath}`)
  }
  return { pid, pid_start: pidStart, boot_id: bootId }
}

/** Write immutable <nativeEpoch>/owner.json once atomically (tmp + fsync + hardlink); existing file wins untouched. */
async function writeImmutableOwnerWitness(
  directory: string,
  epoch: string,
  options: ProcessWitnessOptions = {},
): Promise<void> {
  const witness = await captureProcessWitness(options)
  const ownerPath = join(directory, "owner.json")
  const tmpPath = join(directory, `.owner.json.${process.pid}.${randomUUID()}.tmp`)
  const payload =
    JSON.stringify({
      schema: 1,
      native_epoch: epoch,
      pid: witness.pid,
      pid_start: witness.pid_start,
      boot_id: witness.boot_id,
      created_at: new Date().toISOString(),
    }) + "\n"
  const handle = await open(tmpPath, "wx")
  try {
    await handle.writeFile(payload, "utf8")
    await handle.sync()
  } finally {
    await handle.close()
  }
  try {
    await link(tmpPath, ownerPath)
  } catch (error: any) {
    if (error?.code !== "EEXIST") throw error
  } finally {
    try {
      await unlink(tmpPath)
    } catch (error: any) {
      if (error?.code !== "ENOENT") throw error
    }
  }
}

// @beacon[
//   id=opc-stream@subscribeNative,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=One process observer atomically writes immutable <nativeEpoch>/owner.json carrying whole I-9 (pid, pid_start, boot_id) + created_at before first .jsonl append, drains scalar intake to fixed stream-native root (explicit test root only), emits only hook-delivered facts without hot-load ctx.session.get recovery lookups, and surfaces every writer or subscriber error visibly.,
// ]
function subscribeNative(
  generation: string,
  pluginHash: string,
  nativeRoot: string = DEFAULT_NATIVE_ROOT,
  witnessOptions?: ProcessWitnessOptions,
) {
  const directory = join(nativeRoot, nativeEpoch)
  const file = join(directory, generation + ".jsonl")
  const owners = new Map<object, any>()
  const knownSessions = new Set<string>()
  const steps = new Map<string, boolean>()
  const aggregateSeqs = new Map<string, number>()
  const pending: Record<string, unknown>[] = []
  let sequence = 0
  let writing = false
  let ownerWritten = false
  let stopped = false
  let state = "observing"
  let writerFailed = false
  let feed: any
  let processing = Promise.resolve()
  let processingID: string | undefined
  let overlap: Set<string> | undefined
  const retiring = new Set<object>()
  const feeds = new Set<any>()

  const emit = (fact: Record<string, unknown>) => {
    if (writerFailed) return
    pending.push({
      schema: 2,
      source: "native",
      native_epoch: nativeEpoch,
      plugin_generation: generation,
      plugin_hash: pluginHash,
      pid: process.pid,
      observation_seq: ++sequence,
      observed_at_ms: Date.now(),
      ...fact,
    })
    if (!writing) void drain()
  }
  const drain = async () => {
    writing = true
    try {
      await mkdir(directory, { recursive: true })
      if (!ownerWritten) {
        await writeImmutableOwnerWitness(directory, nativeEpoch, witnessOptions)
        ownerWritten = true
      }
      while (pending.length) {
        const fact = pending.shift()!
        await appendFile(file, JSON.stringify(fact) + "\n")
      }
    } catch (error: any) {
      writerFailed = true
      state = "writer_error"
      pending.length = 0
      console.error(
        JSON.stringify({
          schema: 2,
          source: "native",
          native_epoch: nativeEpoch,
          plugin_generation: generation,
          coverage_code: "native_writer_error",
          error: error?.message ?? String(error),
          observed_at_ms: Date.now(),
        }),
      )
    } finally {
      writing = false
    }
  }

  const observe = async (admission: NonNullable<ReturnType<typeof nativeAdmission>>) => {
    const id = admission.eventID
    if (id && overlap?.has(id)) return
    if (!retiring.size) overlap = undefined
    if (id) overlap?.add(id)
    processingID = id
    try {
      const sid = admission.sessionID
      const key = `${sid}/${admission.assistantMessageID || "?"}`
      if (admission.stepStarted) {
        steps.set(key, admission.openai)
        if (admission.openai) knownSessions.add(sid)
      }
      const aggregate = admission.aggregateID
      const seq = admission.aggregateSeq
      if (aggregate && seq !== undefined) {
        const previous = aggregateSeqs.get(aggregate)
        if (knownSessions.has(sid) && previous !== undefined && seq !== previous + 1) {
          emit({
            type: "observation.generation.gap",
            coverage_code: "native_event_gap",
            aggregate_id: aggregate,
            previous_seq: previous,
            aggregate_seq: seq,
          })
        }
        aggregateSeqs.set(aggregate, seq)
      }
      // Emit only facts established directly by observed hook/step events; no hot-load ctx.session.get recovery lookup.
      if (admission.executionEnd ? !knownSessions.has(sid) : steps.get(key) !== true) return
      if (admission.fact) emit(admission.fact)
    } finally {
      processingID = undefined
    }
  }

  const subscribe = (token: object, context: any, publisher: any, after = Promise.resolve()) => {
    const controller = new AbortController()
    const eventBus = context.event ?? context.events
    if (typeof eventBus?.subscribe !== "function") throw new Error("openai observation event subscription unavailable")
    const rawSub = eventBus.subscribe({ signal: controller.signal })
    const iterator =
      rawSub && typeof rawSub[Symbol.asyncIterator] === "function"
        ? rawSub[Symbol.asyncIterator]()
        : (() => {
            let resolved: Promise<any> | undefined
            const get = () => (resolved ??= Promise.resolve(rawSub))
            return {
              async next() {
                return (await get()).next()
              },
              async return(value?: any) {
                const target = await get()
                return typeof target?.return === "function" ? target.return(value) : { done: true, value }
              },
            }
          })()
    let intakeEnded!: () => void
    const intakeDone = new Promise<void>((resolve) => {
      intakeEnded = resolve
    })
    const current = {
      token,
      publisher,
      controller,
      iterator,
      retired: false,
      done: Promise.resolve(),
      intakeDone,
      ended: false,
      boundary: undefined as { id: string; reached: () => void } | undefined,
      closing: undefined as Promise<void> | undefined,
    }
    feeds.add(current)
    const loop = (async () => {
      let admitted = Promise.resolve()
      let queued = after
      try {
        while (!stopped && !current.retired) {
          const item = await iterator.next()
          if (item.done) break
          const event = item.value
          if (
            event?.type === HANDOFF_TYPE &&
            current.boundary &&
            event.data?.native_epoch === nativeEpoch &&
            event.data?.plugin_generation === generation &&
            event.data?.boundary_id === current.boundary.id
          ) {
            await queued
            current.retired = true
            current.boundary.reached()
            break
          }
          const admission = nativeAdmission(event)
          if (!admission) continue
          queued = queued.then(() => {
            processing = processing
              .then(() => observe(admission))
              .catch((error: any) => {
                if (!stopped) {
                  state = "subscriber_error"
                  console.error(`openai-usage-tap: observe failed: ${error?.message ?? error}`)
                  emit({
                    type: "observation.generation.error",
                    coverage_code: "native_subscriber_error",
                    error: error?.message ?? String(error),
                  })
                }
              })
            admitted = processing
          })
        }
        if (!stopped && !current.retired) {
          state = "subscriber_error"
          emit({ type: "observation.generation.error", coverage_code: "native_subscriber_ended" })
        }
      } catch (error: any) {
        if (!stopped && !current.retired) {
          state = "subscriber_error"
          console.error(`openai-usage-tap: native subscriber failed: ${error?.message ?? error}`)
          emit({
            type: "observation.generation.error",
            coverage_code: "native_subscriber_error",
            error: error?.message ?? String(error),
          })
        }
      } finally {
        current.ended = true
        intakeEnded()
        await queued
        await admitted
      }
    })().finally(() => {
      retiring.delete(current)
      feeds.delete(current)
    })
    current.done = loop
    void loop
    return current
  }

  // @beacon[
  //   id=opc-stream@closeNativeFeed,
  //   slice_labels=opc-basic,
  //   kind=ast,
  //   comment=Before returning a scoped iterator publish and consume its exact ephemeral FIFO fence so all received backlog becomes scalar admission; logs any handoff or iterator close error visibly.,
  // ]
  const closeNativeFeed = (current: ReturnType<typeof subscribe>) => {
    if (current.closing) return current.closing
    current.closing = (async () => {
      try {
        if (!current.ended) {
          const id = randomUUID()
          const reached = new Promise<void>((resolve) => {
            current.boundary = { id, reached: resolve }
          })
          const emitHandoff = current.publisher?.events?.emit ?? current.publisher?.emit
          if (typeof emitHandoff !== "function") throw new Error("openai observation handoff publisher unavailable")
          await emitHandoff.call(current.publisher?.events ?? current.publisher, "handoff", {
            native_epoch: nativeEpoch,
            plugin_generation: generation,
            boundary_id: id,
          })
          await Promise.race([reached, current.intakeDone])
        }
      } catch (error: any) {
        state = "subscriber_error"
        console.error(`openai-usage-tap: handoff fence failed: ${error?.message ?? error}`)
        emit({
          type: "observation.generation.error",
          coverage_code: "native_subscriber_error",
          error: error?.message ?? String(error),
        })
      } finally {
        current.retired = true
        current.controller.abort()
        try {
          await current.iterator.return?.()
        } catch (error: any) {
          console.error(`openai-usage-tap: iterator.return failed during feed close: ${error?.message ?? error}`)
        }
      }
    })()
    return current.closing
  }

  const observer = {
    generation,
    pluginHash,
    state: () => state,
    known: (sid: string) => {
      if (scalarID(sid)) knownSessions.add(sid)
    },
    attach(context: any, publisher: any) {
      const token = {}
      owners.set(token, { context, publisher })
      if (!feed) {
        try {
          feed = subscribe(token, context, publisher)
          emit({ type: "observation.generation.started" })
        } catch (error: any) {
          owners.delete(token)
          if (globalState[OBSERVER] === observer) delete globalState[OBSERVER]
          throw new Error(`openai observation native subscription failed: ${error?.message ?? error}`, { cause: error })
        }
      }
      return async () => {
        if (!owners.delete(token)) return
        if (owners.size) {
          if (feed.token !== token) return
          const old = feed
          retiring.add(old)
          overlap ??= new Set<string>()
          if (processingID) overlap.add(processingID)
          const [next, owner] = owners.entries().next().value!
          let release!: () => void
          const prefix = new Promise<void>((resolve) => {
            release = resolve
          })
          try {
            feed = subscribe(next, owner.context, owner.publisher, prefix)
          } catch (error: any) {
            state = "subscriber_error"
            console.error(`openai-usage-tap: successor subscription failed: ${error?.message ?? error}`)
            emit({
              type: "observation.generation.error",
              coverage_code: "native_subscriber_error",
              error: error?.message ?? String(error),
            })
          }
          try {
            await closeNativeFeed(old)
          } finally {
            release()
          }
          return
        }
        if (globalState[OBSERVER] === observer) delete globalState[OBSERVER]
        await closeNativeFeed(feed)
        stopped = true
        state = writerFailed ? "writer_error" : "retired"
        void Promise.all([...feeds].map((f) => f.done)).then(() => emit({ type: "observation.generation.retired" }))
      }
    },
  }
  return observer
}

export async function setupOpenAIUsageTap(
  ctx: any,
  options: { nativeRoot?: string; witnessOptions?: ProcessWitnessOptions } = {},
) {
  const pluginHash = createHash("sha256").update(await readFile(new URL(import.meta.url))).digest("hex")
  const publisher = await ctx.rpc.register(HANDOFF_RPC, {})
  const native =
    globalState[OBSERVER] ??
    (globalState[OBSERVER] = subscribeNative(
      randomUUID(),
      pluginHash,
      options.nativeRoot ?? DEFAULT_NATIVE_ROOT,
      options.witnessOptions,
    ))
  let cleanup: () => Promise<void>
  try {
    cleanup = native.attach(ctx, publisher)
  } catch (error: any) {
    await publisher.dispose()
    throw new Error(`openai observation native subscription failed: ${error?.message ?? error}`, { cause: error })
  }
  try {
    await ctx.session.hook(
      "model.request",
      (event: any) => {
        if (event.model?.providerID !== OBSERVE_ROUTE_ID || !proxyRoute(event.baseURL)) return
        const headers = event.headers ?? (event.headers = {})
        Object.assign(headers, {
          "x-oc-observe-schema": OBSERVE_SCHEMA,
          "x-oc-observe-call-id": randomUUID(),
          "x-oc-observe-native-epoch": nativeEpoch,
          "x-oc-observe-plugin-generation": native.generation,
          "x-oc-observe-plugin-hash": native.pluginHash,
          "x-oc-observe-kind": scalarID(event.kind) ?? "not known",
          "x-oc-observe-agent": scalarID(event.agent) ?? "not known",
          "x-oc-observe-model": modelRef(event.model) ?? "not known",
          "x-oc-observe-native-state": native.state(),
        })
        native.known(event.sessionID)
      },
      { providerID: OBSERVE_ROUTE_ID },
    )
  } catch (error: any) {
    await cleanup()
    await publisher.dispose()
    throw new Error(`openai observation model.request registration failed: ${error?.message ?? error}`, { cause: error })
  }
  return async () => {
    await cleanup()
    await publisher.dispose()
  }
}

// @beacon[
//   id=auto-beacon@OpenAIUsageTapPlugin,
//   role=OpenAIUsageTapPlugin,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Each location owns a synchronous metadata hook whose header names and schema version come from the wire contract and an event-only lifecycle publisher for the shared observer writing to fixed stream-native root; emits only hook-delivered facts or "not known" with zero ambient env overrides, zero hot-load session.get recovery lookup, and zero silent catches.,
// ]
const OpenAIUsageTapPlugin = {
  id: "opencode-companion.openai-usage-tap",
  setup: (ctx: any) => setupOpenAIUsageTap(ctx),
}

export function getObserverSource(): { generation: string; plugin_hash: string } | null {
  const native = globalState[OBSERVER]
  if (!native || typeof native.generation !== "string" || typeof native.pluginHash !== "string") return null
  return { generation: native.generation, plugin_hash: native.pluginHash }
}

export default OpenAIUsageTapPlugin
