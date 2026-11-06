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
 * One reference-owned global subscriber selects IDs, enums and clocks BEFORE serialization;
 * its generation-owned serialized writer never holds up a model or publisher.
 * Intake admits selected scalars independently of pending identity lookups, so
 * disposing a subscriber scope cannot strand another ending behind that lookup.
 * Native item/call/response IDs permit exact joins; no latest-step/time guess.
 * Activation reaches the next prepared call, not an already wrapped old body.
 */
import { createHash, randomUUID } from "node:crypto"
import { appendFile, mkdir, readFile } from "node:fs/promises"
import { homedir } from "node:os"
import { join } from "node:path"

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

function scalarID(value: unknown): string | undefined {
  return typeof value === "string" && /^[\w.\-:/@#+]+$/.test(value) ? value : undefined
}

function modelRef(model: any): string | undefined {
  return scalarID(model?.providerID) && scalarID(model?.id)
    ? `${model.providerID}/${model.id}${scalarID(model.variant) ? "#" + model.variant : ""}` : undefined
}

function proxyRoute(baseURL: unknown): boolean {
  try {
    if (typeof baseURL !== "string") return false
    const target = new URL(baseURL)
    const configured = new URL(process.env.OPENCODE_PROBE_PROXY_URL || process.env.OC_PROXY_URL ||
      `http://127.0.0.1:${process.env.OC_PROXY_PORT || "4097"}`)
    return target.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(target.hostname) &&
      target.port === configured.port && (target.pathname + "/").startsWith("/openai/")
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
  // The native publisher has already selected its provider metadata namespace.
  if (["session.reasoning.started", "session.reasoning.ended", "session.text.ended", "session.tool.called"].includes(event.type) && scalarID(data.state?.itemId))
    row.item_id = data.state.itemId
  if (["session.step.ended", "session.step.failed"].includes(event.type) && scalarID(data.providerState?.responseId))
    row.response_id = data.providerState.responseId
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
//   slice_labels=opc-basic,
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
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=One process observer drains scalar intake independently of serialized identity lookup; scoped handoff preserves queued endings and exact overlap dedup while shared writer provenance survives until final release.,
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
          const contexts = [...owners.values()]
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
  const subscribe = (token: object, context: any) => {
    const controller = new AbortController()
    const iterator = context.event.subscribe({ signal: controller.signal })[Symbol.asyncIterator]()
    const current = { token, controller, iterator, retired: false, done: Promise.resolve() }
    feeds.add(current)
    const loop = (async () => {
      let admitted = Promise.resolve()
      try {
        while (!stopped && !current.retired) {
          const item = await iterator.next()
          if (item.done) break
          // Keep taking the volatile subscription while identity enrichment waits.
          // Only selected scalars enter the existing shared processing chain; a
          // scope transfer cannot discard a distinct ending behind an old lookup.
          const admission = nativeAdmission(item.value)
          if (!admission) continue
          processing = processing.then(() => observe(admission, context)).catch(() => {
            if (!stopped) {
              state = "subscriber_error"
              emit({ type: "observation.generation.error", coverage_code: "native_subscriber_error" })
            }
          })
          admitted = processing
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
        // This feed's admitted scalars, not its iterator, own their lifetime now.
        // Keep its overlap fence until they cross serialized processing, even if
        // intake fails; setup cleanup joins neither this lookup nor the writer.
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
  const close = async (current: any) => {
    current.retired = true
    current.controller.abort()
    try { await current.iterator.return?.() } catch { /* observer resources only */ }
  }
  const observer = {
    generation, pluginHash,
    state: () => state,
    known: (sid: string) => { if (scalarID(sid)) knownSessions.add(sid) },
    attach(context: any) {
      const token = {}
      owners.set(token, context)
      if (!feed) {
        try {
          feed = subscribe(token, context)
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
          const [next, context] = owners.entries().next().value!
          try { feed = subscribe(next, context) } catch {
            state = "subscriber_error"
            emit({ type: "observation.generation.error", coverage_code: "native_subscriber_error" })
          }
          await close(old)
          return
        }
        stopped = true
        state = writerFailed ? "writer_error" : "retired"
        if (globalState[OBSERVER] === observer) delete globalState[OBSERVER]
        await close(feed)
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
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Each location registers only its metadata hook and a reference to the process native observer; stamps name that actual shared generation/hash/state while proxy response/accounting ownership stays unchanged.,
// ]
const OpenAIUsageTapPlugin = {
  id: "opencode-companion.openai-usage-tap",
  async setup(ctx: any) {
    let pluginHash = "unknown"
    try { pluginHash = createHash("sha256").update(await readFile(new URL(import.meta.url))).digest("hex") } catch { /* coverage stays unknown */ }
    const native = globalState[OBSERVER] ?? (globalState[OBSERVER] = subscribeNative(randomUUID(), pluginHash))
    const cleanup = native.attach(ctx)
    try {
      await ctx.session.hook("model.request", (event: any) => {
        try {
          if (event.model?.providerID !== "openai" || !proxyRoute(event.baseURL)) return
          const headers = event.headers ?? (event.headers = {})
          Object.assign(headers, {
            "x-oc-observe-schema": "2", "x-oc-observe-call-id": randomUUID(),
            "x-oc-observe-native-epoch": nativeEpoch, "x-oc-observe-plugin-generation": native.generation,
            "x-oc-observe-plugin-hash": native.pluginHash, "x-oc-observe-kind": event.kind,
            "x-oc-observe-agent": event.agent, "x-oc-observe-model": modelRef(event.model),
            "x-oc-observe-native-state": native.state(),
          })
          native.known(event.sessionID)
        } catch { /* request remains usable even when metadata is unavailable */ }
      }, { providerID: "openai" })
    } catch {
      await cleanup()
      throw new Error("openai observation model.request registration failed")
    }
    return cleanup
  },
}

export default OpenAIUsageTapPlugin
