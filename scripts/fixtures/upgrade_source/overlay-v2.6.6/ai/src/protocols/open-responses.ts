// ── excerpt · packages/ai/src/protocols/open-responses.ts lines 164–167 · upstream v2.6.6 bd15a6c ──
export type ConfigurationUpdate = {
  readonly type: "configuration_update"
  readonly reasoning: { readonly effort: OpenResponsesOptions.ReasoningEffort }
}
// ── excerpt · packages/ai/src/protocols/open-responses.ts lines 622–622 · upstream v2.6.6 bd15a6c ──
const DEFAULT_EFFORT = "medium"
// ── excerpt · packages/ai/src/protocols/open-responses.ts lines 675–899 · upstream v2.6.6 bd15a6c ──
export const lowerMessages = Effect.fnUntraced(function* (request: LLMRequest, adapter: ProviderAdapter) {
  const input: InputItem[] = []
  const key = metadataKey(request.model)
  const custom = OpenAIFreeform.tools(request)
  // A call's output only follows the whole assistant turn, and Meta rejects a commentary message replayed while a
  // call is waiting for it. Text after a call keeps its place without the phase there; other providers keep the phase.
  const pendingCommentaryRejected = servedByMeta(request)
  const asyncTools = asyncToolsEnabled(request)
  const running = new Set(
    request.messages.flatMap((message) =>
      message.role === "tool" ? message.content.flatMap((part) => (part.running ? [part.id] : [])) : [],
    ),
  )
  const asyncCall = (part: ToolCallPart) => asyncTools && (part.native?.[key]?.async === true || running.has(part.id))
  const customTool = (part: ToolCallPart | ToolResultPart) =>
    part.namespace === undefined ? custom.get(part.name) : undefined

  for (const message of request.messages) {
    const rawMetadata = message.role === "user" || message.role === "assistant" ? message.native?.[key] : undefined
    const metadata = rawMetadata === undefined ? undefined : yield* decodeMessageMetadata(rawMetadata)
    if (message.role === "system") {
      const update = effortUpdate(message)
      if (update) {
        // Consecutive updates are rejected, so a newer one replaces its predecessor.
        const last = input.at(-1)
        if (last !== undefined && "type" in last && last.type === "configuration_update") input.pop()
        input.push({ type: "configuration_update", reasoning: { effort: update.effort ?? DEFAULT_EFFORT } })
        continue
      }
      // Planning folds every marker on routes whose protocol has no `toolUpdates`, so only adapters with
      // `lowerToolChanges` see one.
      const tools = toolsUpdate(message)
      if (tools && adapter.lowerToolChanges) {
        input.push(...(yield* adapter.lowerToolChanges(tools)))
        if (message.content.length === 0) continue
      }
      input.push({
        type: "message",
        role: "developer",
        content: ProviderShared.joinText(yield* ProviderShared.systemUpdateText(adapter.name, message)),
      })
      continue
    }

    if (message.role === "user") {
      const content = yield* Effect.forEach(message.content, (part) => lowerUserContent(part, request, adapter))
      if (content.length > 0)
        input.push({ type: "message", role: "user", content, id: metadata?.itemId, status: metadata?.status })
      continue
    }

    if (message.role === "assistant") {
      const content: TextPart[] = []
      const reasoningItems: Record<string, OpenResponsesReasoningInput> = {}
      const hostedToolItems = new Set<string>()
      let calledTool = false
      const flushText = () => {
        if (content.length === 0) return
        const groups = content.reduce<
          Array<{ id: string | undefined; phase: MessagePhase | null | undefined; parts: TextPart[] }>
        >((groups, part) => {
          const partMetadata = part.native?.[key]
          const id = itemID(part.native, key) ?? metadata?.itemId
          const partPhase = messagePhase(partMetadata?.phase)
          const declared = partPhase === undefined ? metadata?.phase : partPhase
          const phase = calledTool && declared === "commentary" && pendingCommentaryRejected ? undefined : declared
          const group = groups.at(-1)
          if (group && group.id === id && group.phase === phase) group.parts.push(part)
          else groups.push({ id, phase, parts: [part] })
          return groups
        }, [])
        input.push(
          ...groups.map((group) => ({
            type: "message" as const,
            ...(group.id === undefined ? {} : { id: group.id }),
            role: "assistant" as const,
            // Replayed text is a finished input item, even if generation was cut short.
            status: "completed",
            content: group.parts.map((part) => ({ type: "output_text" as const, text: part.text })),
            ...(group.phase === undefined ? {} : { phase: group.phase }),
          })),
        )
        content.splice(0, content.length)
      }
      for (const part of message.content) {
        if (part.type === "compaction") {
          flushText()
          if (part.provider !== request.model.provider || part.encrypted === undefined)
            return yield* ProviderShared.invalidRequest(
              "Compaction state must be replayed to its originating provider and API",
            )
          input.push({ type: "compaction", id: part.id, encrypted_content: part.encrypted })
          continue
        }
        if (part.type === "text") {
          content.push(part)
          continue
        }
        if (part.type === "reasoning") {
          flushText()
          const reasoning = lowerReasoning(part, key)
          if (!reasoning) continue
          const existing = reasoning.id === undefined ? undefined : reasoningItems[reasoning.id]
          if (existing) {
            existing.summary.push(...reasoning.summary)
            if (typeof reasoning.encrypted_content === "string")
              existing.encrypted_content = reasoning.encrypted_content
            continue
          }
          if (reasoning.id !== undefined) reasoningItems[reasoning.id] = reasoning
          input.push(reasoning)
          continue
        }
        if (part.type === "tool-call") {
          flushText()
          if (part.providerExecuted === true) continue
          input.push(lowerToolCall(part, key, customTool(part), asyncCall(part)))
          calledTool = true
          continue
        }
        if (part.type === "tool-result" && part.providerExecuted === true) {
          flushText()
          const id = itemID(part.native, key)
          const hosted =
            part.result.type !== "json"
              ? undefined
              : Schema.is(HostedToolItem)(part.result.value)
                ? part.result.value
                : adapter.restoreHostedToolItem?.(part.result.value)
          if (id !== undefined && hosted?.id === id) {
            if (!hostedToolItems.has(id)) {
              input.push(hosted)
              hostedToolItems.add(id)
            }
            continue
          }
          const content: ReadonlyArray<Content> =
            part.result.type === "content"
              ? part.result.value
              : [{ type: "text", text: ProviderShared.toolResultText(part) }]
          input.push({
            type: "message",
            role: "user",
            content: yield* Effect.forEach(content, (item) => lowerToolResultContentItem(item, request, adapter)),
          })
          continue
        }
        if (part.type === "media") {
          flushText()
          // Responses has no assistant-authored image item; replay generated media (e.g. from Gemini) as user input.
          input.push({
            type: "message",
            role: "user",
            content: [yield* lowerMedia(part, request, adapter)],
          })
          continue
        }
        return yield* ProviderShared.unsupportedContent(adapter.name, "assistant", [
          "text",
          "reasoning",
          "tool-call",
          "tool-result",
          "media",
        ])
      }
      flushText()
      continue
    }

    for (const part of message.content) {
      // An async call's running result has no output: the call stays unanswered until its final result.
      if (part.running) continue
      input.push({
        type: customTool(part) ? "custom_tool_call_output" : "function_call_output",
        call_id: part.id,
        output: yield* lowerToolResultOutput(part, request, adapter),
      })
    }
  }

  return input
})

// The system prompt leads `input` as a developer message: GPT-6.2 models never cache top-level `instructions`.
export const lowerConversation = Effect.fnUntraced(function* (request: LLMRequest, adapter: ProviderAdapter) {
  const system = ProviderShared.joinText(request.system)
  const messages = yield* lowerMessages(request, adapter)
  return {
    model: request.model.id,
    input: [
      ...(system ? [{ type: "message" as const, role: "developer" as const, content: system }] : []),
      ...(servedByMeta(request) ? attachToolMedia(messages) : messages),
    ],
  }
})

export const lowerGeneration = (request: LLMRequest, options = OpenResponsesOptions.resolve(request)) => {
  const cacheKey = ProviderShared.promptCacheKey(request)
  const parallelToolCalls = resolveParallelToolCalls(request, options)
  return {
    stream: true as const,
    max_output_tokens: request.maxTokens,
    temperature: request.temperature,
    top_p: request.topP,
    presence_penalty: request.presencePenalty,
    frequency_penalty: request.frequencyPenalty,
    ...(options.store !== undefined ? { store: options.store } : {}),
    ...(options.metadata ? { metadata: options.metadata } : {}),
    ...(options.safetyIdentifier ? { safety_identifier: options.safetyIdentifier } : {}),
    ...(options.streamOptions?.includeObfuscation !== undefined
      ? { stream_options: { include_obfuscation: options.streamOptions.includeObfuscation } }
      : {}),
    ...(options.topLogprobs !== undefined ? { top_logprobs: options.topLogprobs } : {}),
    ...(cacheKey ? { prompt_cache_key: cacheKey } : {}),
    ...(options.include ? { include: options.include } : {}),
    ...(options.reasoningEffort || options.reasoningSummary
      ? { reasoning: { effort: options.reasoningEffort, summary: options.reasoningSummary } }
      : {}),
    ...(options.textVerbosity ? { text: { verbosity: options.textVerbosity } } : {}),
    ...(options.serviceTier ? { service_tier: options.serviceTier } : {}),
    ...(options.maxToolCalls !== undefined ? { max_tool_calls: options.maxToolCalls } : {}),
    ...(parallelToolCalls !== undefined ? { parallel_tool_calls: parallelToolCalls } : {}),
    ...(options.truncation ? { truncation: options.truncation } : {}),
  }
}
// ── excerpt · packages/ai/src/protocols/open-responses.ts lines 1027–1033 · upstream v2.6.6 bd15a6c ──
export const metadataKey = (model: LLMRequest["model"]) => model.api.metadataKey ?? "openresponses"

export const nativeMetadata = (state: ParserState, metadata: Record<string, unknown>): NativeMetadata => ({
  [state.metadataKey]: metadata,
})

export type StepResult = readonly [ParserState, ReadonlyArray<StreamEvent>]
// ── excerpt · packages/ai/src/protocols/open-responses.ts lines 1202–1205 · upstream v2.6.6 bd15a6c ──
const reasoningMetadata = (state: ParserState, item: OutputItem) =>
  nativeMetadata(state, { itemId: item.id, reasoningEncryptedContent: item.encrypted_content ?? null })

// Responses APIs normally stream reasoning items in this order:
// ── excerpt · packages/ai/src/protocols/open-responses.ts lines 1263–1303 · upstream v2.6.6 bd15a6c ──
  if ((item.type !== "function_call" && item.type !== "custom_tool_call") || !item.call_id) return [state, NO_EVENTS]
  if (state.tools[item.id] !== undefined) return [state, NO_EVENTS]
  const custom = item.type === "custom_tool_call"
  const metadata = callMetadata(state, item, custom)
  const events: StreamEvent[] = []
  const lifecycle = Lifecycle.start(state.lifecycle)
  const tools = ToolStream.start(state.tools, item.id, {
    id: item.call_id,
    name: item.name ?? "",
    namespace: item.namespace,
    input: custom ? "" : (item.arguments ?? ""),
    native: metadata,
  })
  const opened = custom
    ? ToolStream.append(tools, item.id, OpenAIFreeform.streamStart(state.custom.get(item.name ?? ""), rawInput(item)))
    : undefined
  return [
    { ...state, lifecycle, tools: opened?.tools ?? tools },
    [
      ...events,
      StreamEvent.toolInputStart({
        id: item.call_id,
        name: item.name ?? "",
        namespace: item.namespace,
        native: metadata,
      }),
      ...(opened?.events ?? []),
    ],
  ]
}

// An async call's flag is kept for replay.
const callMetadata = (state: ParserState, item: OutputItem, custom: boolean) =>
  nativeMetadata(state, {
    ...OpenAIFreeform.metadata(item.id, custom),
    ...(item.async === true ? { async: true } : {}),
  })

const rawInput = (item: OutputItem) => (typeof item.input === "string" ? item.input : "")

const onReasoningSummaryPartAdded = (state: ParserState, event: Event): StepResult => {
// ── excerpt · packages/ai/src/protocols/open-responses.ts lines 1497–1565 · upstream v2.6.6 bd15a6c ──
const onResponseFinish = Effect.fnUntraced(function* (state: ParserState, event: Event) {
  let current = state
  const events: StreamEvent[] = []
  if (event.type === "response.completed") {
    // An output item's array position is its output index.
    for (const item of (event.response?.output ?? []).map((item, index) => resolveItem(state, item, index))) {
      // Terminal recovery cannot insert a checkpoint before already-emitted content.
      if (item.type === "compaction" && state.lifecycle.started && !state.completedCompactions.has(item.id))
        return yield* ProviderShared.eventError(
          state.id,
          "Cannot recover a compaction checkpoint after output has been emitted",
        )
      const recoverable =
        item.type === "compaction" ||
        ((item.type === "function_call" || item.type === "custom_tool_call") && current.tools[item.id] !== undefined)
      if (!recoverable) continue
      const [next, emitted] = yield* onOutputItemDone(current, item)
      current = next
      events.push(...emitted)
    }
    // Some compatible providers omit output_item.done even after completing the response.
    const open = OpenAIFreeform.close(
      current.tools,
      Object.keys(current.tools).filter((key) => current.tools[key]?.native?.[current.metadataKey]?.custom === true),
      current.custom,
      current.metadataKey,
    )
    events.push(...open.events)
    const pending = yield* ToolStream.finishAll(current.id, open.tools)
    current = {
      ...current,
      tools: pending.tools,
      hasFunctionCall:
        current.hasFunctionCall ||
        pending.events.some((event) => event.type === "tool-call" || event.type === "tool-input-error"),
    }
    events.push(...pending.events)
  }
  // Some streams omit output_item.done. Reconcile open fragments before finish closes them.
  for (const [id, item] of Object.entries(current.reasoningItems)) {
    const text = reasoningText(item)
    if (text === undefined) continue
    for (const [index, status] of Object.entries(item.summaryParts)) {
      if (status === "concluded") continue
      current = {
        ...current,
        lifecycle: Lifecycle.reasoningEnd(current.lifecycle, events, `${id}:${index}`, undefined, text),
      }
    }
  }
  const reason = mapFinishReason(event, current.hasFunctionCall)
  const lifecycle = Lifecycle.finish(current.lifecycle, events, {
    reason,
    raw: event.response?.incomplete_details?.reason,
    ...(reason === "content-filter" ? { detail: contentFilterCategory(event.response?.content_filters) } : {}),
    // Copilot reports its billing on the terminal event, beside `response`.
    usage: mapUsage(event.response?.usage, current.metadataKey, event, event.response),
    native:
      event.response?.id || event.response?.service_tier
        ? nativeMetadata(current, {
            responseId: event.response.id,
            serviceTier: event.response.service_tier,
          })
        : undefined,
  })
  return [{ ...current, lifecycle }, events] satisfies StepResult
})

/** Error code and message from wherever the frame put them; top-level fields win over nested ones. */
