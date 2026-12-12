/**
 * openai-usage-tap.ts — request metadata and public-native scalar observation only.
 *
 * Plan calls use the payload proxy's /openai/v1 route. Its existing relay is the
 * sole response reader and the off-path accounting owner of openai-usage.jsonl.
 * This stable filename/ID replaces the old body tap through the normal overlay.
 * No HTTP-body hook or adapter is installed here. Direct provider calls still
 * work, without a proxy usage witness. Missing usage is unknown, never zero.
 *
 * One UUID per prepared model.request and the actual process observer provenance
 * travel in private headers consumed by that local proxy. The hook has no I/O.
 * Every header name, the observe schema version and the route identity come from
 * config/proxy_wire_contract.json through companion-schema.ts, and the transport route
 * table is validated at module load: a config this plugin cannot read refuses it.
 * One reference-owned global subscriber selects IDs, enums and clocks BEFORE serialization;
 * its generation-owned serialized writer never holds up a model or publisher.
 * Intake admits selected scalars independently of pending identity lookups, so
 * disposing a subscriber scope first admits its received backlog through an
 * exact ephemeral in-process handoff marker, never a quiet/count/time guess.
 * Native item/call/response IDs permit exact joins; no latest-step/time guess.
 * Activation reaches the next prepared call, not an already wrapped old body.
 */
import { createHash, randomUUID } from "node:crypto"
import { appendFile, mkdir, readFile } from "node:fs/promises"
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
const NATIVE_ROOT = process.env.OC_STREAM_NATIVE_ROOT || join(
  process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "opencode-companion", "stream-native",
)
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
  events: { handoff: { schema: {
    type: "object", properties: {
      native_epoch: { type: "string" }, plugin_generation: { type: "string" }, boundary_id: { type: "string" },
    }, required: ["native_epoch", "plugin_generation", "boundary_id"], additionalProperties: false,
  } } },
} as const
const HANDOFF_TYPE = `rpc.${HANDOFF_RPC.id}.handoff`

function scalarID(value: unknown): string | undefined {
  return typeof value === "string" && /^[\w.\-:/@#+]+$/.test(value) ? value : undefined
}

function modelRef(model: any): string | undefined {
  return scalarID(model?.providerID) && scalarID(model?.id)
    ? `${model.providerID}/${model.id}${scalarID(model.variant) ? "#" + model.variant : ""}` : undefined
}

function proxyRoute(baseURL: unknown): boolean {
  if (!isProxyUrl(baseURL)) return false
  try {
    const target = new URL(baseURL as string)
    const routePrefix = `/${OBSERVE_ROUTE_ID}/`
    return OBSERVE_PATH_PREFIX.startsWith(routePrefix) && (target.pathname + "/").startsWith(routePrefix)
  } catch {
    return false
  }
}

/** Scalar selection is the boundary: never serialize event.data/state wholesale. */
function nativeScalars(event: any): Record<string, unknown> | undefined {
  if (!SELECTED.has(event?.type)) return
  const data = event?.data
  if (!scalarID(event.id) || !scalarID(data?.sessionID) || !Number.isFinite(event.created)) return
  const row: Record<string, unknown> = {
    type: event.type, event_id: event.id, created: event.created, session_id: data.sessionID,
  }
  for (const [key, value] of [
    ["assistant_message_id", data.assistantMessageID], ["aggregate_id", event.durable?.aggregateID],
    ["agent", data.agent], ["model", modelRef(data.model)],
  ]) if (scalarID(value)) row[key as string] = value
  if (Number.isInteger(event.durable?.seq)) row.aggregate_seq = event.durable.seq
  if (event.type.startsWith("session.tool.") && scalarID(data.id)) row.provider_call_id = data.id
  // The native publisher has already selected its provider metadata namespace: `native` since
  // OpenCode 2.2 (earlier: the content events' `state`, the step events' `providerState`).
  const itemID = (data.native ?? data.state)?.itemId
  if (["session.reasoning.started", "session.reasoning.ended", "session.text.ended", "session.tool.called"].includes(event.type) && scalarID(itemID))
    row.item_id = itemID
  const responseID = (data.native ?? data.providerState)?.responseId
  if (["session.step.ended", "session.step.failed"].includes(event.type) && scalarID(responseID))
    row.response_id = responseID
  if (event.type === "session.retry.scheduled") {
    if (Number.isFinite(data.attempt)) row.retry_attempt = data.attempt
    if (Number.isFinite(data.at)) row.retry_at = data.at
  }
  if (event.type === "session.execution.interrupted" && ["user", "superseded", "inactivity", "shutdown"].includes(data.reason))
    row.interrupted_reason = data.reason
  return row
}

// @beacon[
//   id=opc-stream@nativeAdmission,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Selects only scalar identity sequence attribution and native facts before asynchronous observation; no raw event body is carried behind a pending session lookup.,
// ]
function nativeAdmission(event: any) {
  const sessionID = scalarID(event?.data?.sessionID)
  if (!sessionID) return
  const stepStarted = event.type === "session.step.started"
  const location = event.location
  return {
    eventID: scalarID(event.id), sessionID,
    assistantMessageID: scalarID(event.data?.assistantMessageID),
    aggregateID: scalarID(event.durable?.aggregateID),
    aggregateSeq: Number.isInteger(event.durable?.seq) ? event.durable.seq : undefined,
    stepStarted, openai: stepStarted && event.data?.model?.providerID === "openai",
    executionEnd: EXECUTION_ENDS.has(event.type),
    location: typeof location?.directory === "string" &&
      (location.workspaceID === undefined || typeof location.workspaceID === "string")
      ? { directory: location.directory, workspaceID: location.workspaceID } : undefined,
    fact: nativeScalars(event),
  }
}

// @beacon[
//   id=opc-stream@subscribeNative,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=One process observer drains scalar intake independently of identity lookup and consumes an exact ephemeral bus fence before scope return; received backlog and overlap dedup retain one writer provenance through retirement.,
// ]
function subscribeNative(generation: string, pluginHash: string) {
  const directory = join(NATIVE_ROOT, nativeEpoch)
  const file = join(directory, generation + ".jsonl")
  const owners = new Map<object, any>()
  const knownSessions = new Set<string>()
  const steps = new Map<string, boolean>()
  const aggregateSeqs = new Map<string, number>()
  const pending: Record<string, unknown>[] = []
  let sequence = 0
  let writing = false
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
    pending.push({ schema: 2, source: "native", native_epoch: nativeEpoch, plugin_generation: generation,
      plugin_hash: pluginHash, pid: process.pid, observation_seq: ++sequence, observed_at_ms: Date.now(), ...fact })
    if (!writing) void drain()
  }
  const drain = async () => {
    writing = true
    try {
      await mkdir(directory, { recursive: true })
      while (pending.length) {
        const fact = pending.shift()!
        await appendFile(file, JSON.stringify(fact) + "\n")
      }
    } catch {
      writerFailed = true
      state = "writer_error"
      pending.length = 0
      // If disk itself failed, this remaining surface carries only fixed codes/IDs.
      console.error(JSON.stringify({ schema: 2, source: "native", native_epoch: nativeEpoch,
        plugin_generation: generation, coverage_code: "native_writer_error", observed_at_ms: Date.now() }))
    } finally {
      writing = false
    }
  }

  const observe = async (admission: NonNullable<ReturnType<typeof nativeAdmission>>, admittedContext: any) => {
    const id = admission.eventID
    if (id && overlap?.has(id)) return
    // Retain the handoff fence until the successor crosses the retired
    // stream's delivered IDs. A slow replacement must not lose its dedup
    // merely because the old iterator finished first. Bus order is preserved.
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
        if (knownSessions.has(sid) && previous !== undefined && seq !== previous + 1)
          emit({ type: "observation.generation.gap", coverage_code: "native_event_gap",
            aggregate_id: aggregate, previous_seq: previous, aggregate_seq: seq })
        aggregateSeqs.set(aggregate, seq)
      }
      // After a hot-load gap, an execution end can still resolve earlier facts.
      // Only scalar session identity/model is consulted, off the publisher path.
      if (admission.executionEnd && !knownSessions.has(sid)) {
        try {
          // Use a currently attached context, preferring exact structural
          // location identity. No path/string normalization or time affinity.
          const contexts = [...owners.values()].map(owner => owner.context)
          const selected = contexts.find(c => admission.location && c.location?.directory === admission.location.directory &&
            c.location?.workspaceID === admission.location.workspaceID) ?? contexts[0] ?? admittedContext
          const result = await selected.session.get({ sessionID: sid })
          const session = result?.data ?? result
          if (session?.model?.providerID === "openai") knownSessions.add(sid)
        } catch {
          emit({ type: "observation.generation.gap", coverage_code: "native_session_identity_unavailable" })
        }
      }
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
    // OpenCode's live bus answers synchronously with an async iterable; a Promise-shaped double is awaited on
    // first next()/return() instead of here, so a scope that closes immediately still sees its own iterator.
    const iterator = rawSub && typeof rawSub[Symbol.asyncIterator] === "function"
      ? rawSub[Symbol.asyncIterator]()
      : (() => {
          let resolved: Promise<any> | undefined
          const get = () => (resolved ??= Promise.resolve(rawSub))
          return {
            async next() { return (await get()).next() },
            async return(value?: any) {
              const target = await get()
              return typeof target?.return === "function" ? target.return(value) : { done: true, value }
            },
          }
        })()
    let intakeEnded!: () => void
    const intakeDone = new Promise<void>(resolve => { intakeEnded = resolve })
    const current = { token, publisher, controller, iterator, retired: false, done: Promise.resolve(),
      intakeDone, ended: false, boundary: undefined as { id: string, reached: () => void } | undefined,
      closing: undefined as Promise<void> | undefined }
    feeds.add(current)
    const loop = (async () => {
      let admitted = Promise.resolve()
      let queued = after
      try {
        while (!stopped && !current.retired) {
          const item = await iterator.next()
          if (item.done) break
          const event = item.value
          if (event?.type === HANDOFF_TYPE && current.boundary &&
              event.data?.native_epoch === nativeEpoch && event.data?.plugin_generation === generation &&
              event.data?.boundary_id === current.boundary.id) {
            // FIFO receipt positively covers every earlier item in this old
            // subscription, including items not selected at cleanup entry.
            await queued
            current.retired = true
            current.boundary.reached()
            break
          }
          // Keep taking the volatile subscription while identity enrichment waits.
          // Only selected scalars enter the existing shared processing chain; a
          // scope transfer cannot discard a distinct ending behind an old lookup.
          const admission = nativeAdmission(event)
          if (!admission) continue
          // A successor can receive newer facts before the old feed has read
          // its prefix. Commit its selected admissions only after that prefix's
          // positive boundary, without pausing either subscription's intake.
          queued = queued.then(() => {
            processing = processing.then(() => observe(admission, context)).catch(() => {
              if (!stopped) {
                state = "subscriber_error"
                emit({ type: "observation.generation.error", coverage_code: "native_subscriber_error" })
              }
            })
            admitted = processing
          })
        }
        if (!stopped && !current.retired) {
          state = "subscriber_error"
          emit({ type: "observation.generation.error", coverage_code: "native_subscriber_ended" })
        }
      } catch {
        if (!stopped && !current.retired) {
          state = "subscriber_error"
          emit({ type: "observation.generation.error", coverage_code: "native_subscriber_error" })
        }
      } finally {
        current.ended = true
        intakeEnded()
        // This feed's admitted scalars, not its iterator, own their lifetime now.
        // Keep its overlap fence until they cross serialized processing, even if
        // intake fails; setup cleanup joins neither this lookup nor the writer.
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
  //   comment=Before returning a scoped iterator publish and consume its exact ephemeral FIFO fence so all received backlog becomes scalar admission; waits on neither identity enrichment nor model work or writer I/O.,
  // ]
  const closeNativeFeed = (current: ReturnType<typeof subscribe>) => {
    if (current.closing) return current.closing
    current.closing = (async () => {
      try {
        if (!current.ended) {
          const id = randomUUID()
          const reached = new Promise<void>(resolve => { current.boundary = { id, reached: resolve } })
          const emitHandoff = current.publisher?.events?.emit ?? current.publisher?.emit
          if (typeof emitHandoff !== "function") throw new Error("openai observation handoff publisher unavailable")
          await emitHandoff.call(current.publisher?.events ?? current.publisher, "handoff", {
            native_epoch: nativeEpoch, plugin_generation: generation, boundary_id: id,
          })
          // A genuine ended/failed iterator is already qualified by its feed;
          // a live one must positively consume our marker, never infer emptiness.
          await Promise.race([reached, current.intakeDone])
        }
      } catch {
        state = "subscriber_error"
        emit({ type: "observation.generation.error", coverage_code: "native_subscriber_error" })
      } finally {
        current.retired = true
        current.controller.abort()
        try { await current.iterator.return?.() } catch { /* observer resources only */ }
      }
    })()
    return current.closing
  }
  const observer = {
    generation, pluginHash,
    state: () => state,
    known: (sid: string) => { if (scalarID(sid)) knownSessions.add(sid) },
    attach(context: any, publisher: any) {
      const token = {}
      owners.set(token, { context, publisher })
      if (!feed) {
        try {
          feed = subscribe(token, context, publisher)
          emit({ type: "observation.generation.started" })
        } catch {
          owners.delete(token)
          if (globalState[OBSERVER] === observer) delete globalState[OBSERVER]
          throw new Error("openai observation native subscription failed")
        }
      }
      return async () => {
        if (!owners.delete(token)) return
        if (owners.size) {
          if (feed.token !== token) return
          // Promise-plugin scopes close their own iterators on unload. Attach
          // the successor BEFORE releasing this scope, carrying one writer and
          // exact shared step/session/sequence state, not a second observer.
          const old = feed
          retiring.add(old)
          overlap ??= new Set<string>()
          if (processingID) overlap.add(processingID)
          const [next, owner] = owners.entries().next().value!
          let release!: () => void
          const prefix = new Promise<void>(resolve => { release = resolve })
          try { feed = subscribe(next, owner.context, owner.publisher, prefix) } catch {
            state = "subscriber_error"
            emit({ type: "observation.generation.error", coverage_code: "native_subscriber_error" })
          }
          try { await closeNativeFeed(old) } finally { release() }
          return
        }
        if (globalState[OBSERVER] === observer) delete globalState[OBSERVER]
        await closeNativeFeed(feed)
        stopped = true
        state = writerFailed ? "writer_error" : "retired"
        // Final observer retirement follows admitted scalar processing without
        // making setup disposal (or any model callback) join the writer/lookup.
        void Promise.all([...feeds].map(f => f.done)).then(() => emit({ type: "observation.generation.retired" }))
        // No writer join, body/finalizer wait, or native-work cancellation.
      }
    }
  }
  return observer
}

// @beacon[
//   id=auto-beacon@OpenAIUsageTapPlugin,
//   role=OpenAIUsageTapPlugin,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Each location owns a synchronous metadata hook whose header names and schema version come from the wire contract and an event-only lifecycle publisher for the shared observer; the route identity is validated at load, actual generation/hash/state remain truthful and no model callback emits or waits on the private drain fence.,
// ]
const OpenAIUsageTapPlugin = {
  id: "opencode-companion.openai-usage-tap",
  async setup(ctx: any) {
    let pluginHash = "unknown"
    try { pluginHash = createHash("sha256").update(await readFile(new URL(import.meta.url))).digest("hex") } catch { /* coverage stays unknown */ }
    // Acquire while setup's scope is open; cleanup must not acquire a resource
    // from an already-closing scope. This publisher outlives our cleanup fence.
    const publisher = await ctx.rpc.register(HANDOFF_RPC, {})
    const native = globalState[OBSERVER] ?? (globalState[OBSERVER] = subscribeNative(randomUUID(), pluginHash))
    let cleanup: () => Promise<void>
    try { cleanup = native.attach(ctx, publisher) } catch {
      await publisher.dispose()
      throw new Error("openai observation native subscription failed")
    }
    try {
      await ctx.session.hook("model.request", (event: any) => {
        try {
          if (event.model?.providerID !== OBSERVE_ROUTE_ID || !proxyRoute(event.baseURL)) return
          const headers = event.headers ?? (event.headers = {})
          Object.assign(headers, {
            "x-oc-observe-schema": OBSERVE_SCHEMA, "x-oc-observe-call-id": randomUUID(),
            "x-oc-observe-native-epoch": nativeEpoch, "x-oc-observe-plugin-generation": native.generation,
            "x-oc-observe-plugin-hash": native.pluginHash, "x-oc-observe-kind": event.kind,
            "x-oc-observe-agent": event.agent, "x-oc-observe-model": modelRef(event.model),
            "x-oc-observe-native-state": native.state(),
          })
          native.known(event.sessionID)
        } catch { /* request remains usable even when metadata is unavailable */ }
      }, { providerID: OBSERVE_ROUTE_ID })
    } catch {
      await cleanup()
      await publisher.dispose()
      throw new Error("openai observation model.request registration failed")
    }
    return async () => { await cleanup(); await publisher.dispose() }
  },
}

export function getObserverSource(): { generation: string; plugin_hash: string } | null {
  const native = globalState[OBSERVER]
  if (!native || typeof native.generation !== "string" || typeof native.pluginHash !== "string") return null
  return { generation: native.generation, plugin_hash: native.pluginHash }
}

export default OpenAIUsageTapPlugin
