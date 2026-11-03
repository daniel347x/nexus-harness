/**
 * openai-usage-tap.ts — request metadata and public-native scalar observation only.
 *
 * Plan calls use the payload proxy's /openai/v1 route. Its existing relay is the
 * sole response reader and the off-path accounting owner of openai-usage.jsonl.
 * This stable filename/ID replaces the old body tap through the normal overlay.
 * No HTTP-body hook or adapter is installed here. Direct provider calls still
 * work, without a proxy usage witness. Missing usage is unknown, never zero.
 *
 * One UUID per prepared model.request and process/setup provenance travel in
 * private headers consumed by that local proxy. The hook has no I/O. A scoped
 * public-event subscriber selects IDs, enums and clocks BEFORE serialization;
 * its generation-owned serialized writer never holds up a model or publisher.
 * Native item/call/response IDs permit exact joins; no latest-step/time guess.
 * Activation reaches the next prepared call, not an already wrapped old body.
 */
import { createHash, randomUUID } from "node:crypto"
import { appendFile, mkdir, readFile } from "node:fs/promises"
import { homedir } from "node:os"
import { join } from "node:path"

const EPOCH = Symbol.for("opencode-companion.stream-native.epoch")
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
//   id=opc-stream@subscribeNative,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Selects content-free public OpenAI event witnesses into one setup-owned asynchronous writer and returns only scoped observer cleanup; never reads a model body or controls a session.,
// ]
function subscribeNative(ctx: any, generation: string, pluginHash: string) {
  const directory = join(NATIVE_ROOT, nativeEpoch)
  const file = join(directory, generation + ".jsonl")
  const controller = new AbortController()
  const iterator = ctx.event.subscribe({ signal: controller.signal })[Symbol.asyncIterator]()
  const knownSessions = new Set<string>()
  const steps = new Map<string, boolean>()
  const aggregateSeqs = new Map<string, number>()
  const pending: Record<string, unknown>[] = []
  let sequence = 0
  let writing = false
  let stopped = false
  let state = "observing"
  let writerFailed = false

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

  emit({ type: "observation.generation.started" })
  const loop = (async () => {
    while (!stopped) {
      const item = await iterator.next()
      if (item.done || stopped) break
      const event: any = item.value
      const data = event?.data
      const sid = scalarID(data?.sessionID)
      if (!sid) continue
      const key = `${sid}/${scalarID(data?.assistantMessageID) || "?"}`
      if (event.type === "session.step.started") {
        const openai = data.model?.providerID === "openai"
        steps.set(key, openai)
        if (openai) knownSessions.add(sid)
      }
      const aggregate = scalarID(event.durable?.aggregateID)
      const seq = event.durable?.seq
      if (aggregate && Number.isInteger(seq)) {
        const previous = aggregateSeqs.get(aggregate)
        if (knownSessions.has(sid) && previous !== undefined && seq !== previous + 1)
          emit({ type: "observation.generation.gap", coverage_code: "native_event_gap",
            aggregate_id: aggregate, previous_seq: previous, aggregate_seq: seq })
        aggregateSeqs.set(aggregate, seq)
      }
      // After a hot-load gap, an execution end can still resolve earlier facts.
      // Only scalar session identity/model is consulted, off the publisher path.
      if (EXECUTION_ENDS.has(event.type) && !knownSessions.has(sid)) {
        try {
          const result = await ctx.session.get({ sessionID: sid })
          const session = result?.data ?? result
          if (session?.model?.providerID === "openai") knownSessions.add(sid)
        } catch {
          emit({ type: "observation.generation.gap", coverage_code: "native_session_identity_unavailable" })
        }
      }
      if (stopped) break
      if (EXECUTION_ENDS.has(event.type) ? !knownSessions.has(sid) : steps.get(key) !== true) continue
      const fact = nativeScalars(event)
      if (fact) emit(fact)
    }
    if (!stopped) {
      state = "subscriber_error"
      emit({ type: "observation.generation.error", coverage_code: "native_subscriber_ended" })
    }
  })().catch(() => {
    if (!stopped) {
      state = "subscriber_error"
      emit({ type: "observation.generation.error", coverage_code: "native_subscriber_error" })
    }
  })

  return {
    state: () => state,
    known: (sid: string) => { if (scalarID(sid)) knownSessions.add(sid) },
    async cleanup() {
      if (stopped) return
      stopped = true
      state = writerFailed ? "writer_error" : "retired"
      controller.abort()
      try { await iterator.return?.() } catch { /* observer resources only */ }
      emit({ type: "observation.generation.retired" })
      // No writer join, body/finalizer wait, or native-work cancellation.
      void loop
    },
  }
}

// @beacon[
//   id=auto-beacon@OpenAIUsageTapPlugin,
//   role=OpenAIUsageTapPlugin,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Metadata-only model.request stamps on the local proxy route plus a scoped public-native scalar subscriber; the proxy alone reads responses and writes usage accounting.,
// ]
const OpenAIUsageTapPlugin = {
  id: "opencode-companion.openai-usage-tap",
  async setup(ctx: any) {
    const generation = randomUUID()
    let pluginHash = "unknown"
    try { pluginHash = createHash("sha256").update(await readFile(new URL(import.meta.url))).digest("hex") } catch { /* coverage stays unknown */ }
    const native = subscribeNative(ctx, generation, pluginHash)
    try {
      await ctx.session.hook("model.request", (event: any) => {
        try {
          if (event.model?.providerID !== "openai" || !proxyRoute(event.baseURL)) return
          const headers = event.headers ?? (event.headers = {})
          Object.assign(headers, {
            "x-oc-observe-schema": "2", "x-oc-observe-call-id": randomUUID(),
            "x-oc-observe-native-epoch": nativeEpoch, "x-oc-observe-plugin-generation": generation,
            "x-oc-observe-plugin-hash": pluginHash, "x-oc-observe-kind": event.kind,
            "x-oc-observe-agent": event.agent, "x-oc-observe-model": modelRef(event.model),
            "x-oc-observe-native-state": native.state(),
          })
          native.known(event.sessionID)
        } catch { /* request remains usable even when metadata is unavailable */ }
      }, { providerID: "openai" })
    } catch {
      await native.cleanup()
      throw new Error("openai observation model.request registration failed")
    }
    return () => native.cleanup()
  },
}

export default OpenAIUsageTapPlugin
