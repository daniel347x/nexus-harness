// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 87–90 · upstream v2.6.6 bd15a6c ──
const PERSISTENT_ITEMS = new Set(["reasoning_deadline", "current_time_reminder", "clock_call", "clock_call_output"])

const isPersistentWireItem = (item: unknown) =>
  ProviderShared.isRecord(item) && typeof item.type === "string" && PERSISTENT_ITEMS.has(item.type)
// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 191–201 · upstream v2.6.6 bd15a6c ──
const supportsEffortUpdates = (request: LLMRequest) => {
  if (request.native?.contextManagement !== undefined) return false
  // Persistent reasoning sends no effort at all.
  if (persistentReasoningRequested(request)) return false
  if (request.native?.reasoningMode === "pro") return false
  if (Schema.is(Schema.Struct({ mode: Schema.Literal("pro") }))(request.http?.body?.reasoning)) return false
  const override = request.model.capabilities?.reasoning?.updates
  if (override !== undefined) return override
  const match = /(?:^|\/)gpt-(\d+)(?:\.\d+)?(?:-|$)/i.exec(request.model.id)
  return match !== null && Number(match[1]) >= 6
}
// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 338–388 · upstream v2.6.6 bd15a6c ──
const fromRequest = Effect.fn("OpenAIResponses.fromRequest")(function* (
  request: LLMRequest,
): Effect.fn.Return<OpenAIResponsesBody, AIError> {
  const management = yield* ProviderShared.validateWith(
    Schema.decodeUnknownEffect(Schema.UndefinedOr(ContextManagement)),
  )(request.native?.contextManagement)
  const experimental = yield* decodeExperimental(request.native?.experimental)
  const persistent = experimental?.persistentReasoning
  const options = OpenResponsesOptions.resolve(request)
  if (persistent && options.truncation === "auto")
    return yield* ProviderShared.invalidRequest('OpenAI persistent reasoning requires truncation: "disabled"')
  const reasoning = Schema.decodeUnknownSync(ReasoningOptions)(request.native ?? {})
  const updates = resolveEffortUpdates(request, options.reasoningEffort)
  // Persistent reasoning replaces the effort: OpenAI rejects a request that sets both.
  const generation = OpenResponses.lowerGeneration(request, {
    ...options,
    reasoningEffort: persistent ? undefined : updates.effort,
  })
  const custom = OpenAIFreeform.tools(request)
  const layout = yield* lowerToolLayout(request, custom)
  const conversation = yield* OpenResponses.lowerConversation(updates.request, {
    ...adapter,
    lowerToolChanges: toolChangeLowering(layout.head.length > 0, custom),
  })
  return {
    model: conversation.model,
    // OpenAI treats a history holding timing items as persistent, so they go only while it stays on.
    input: [
      ...layout.head,
      ...(persistent ? conversation.input : conversation.input.filter((item) => !isPersistentWireItem(item))),
    ],
    ...generation,
    ...Cache.openAIRequestTTL(requestTTL(request)),
    ...(generation.reasoning || reasoning.reasoningMode || reasoning.reasoningContext || persistent
      ? {
          reasoning: {
            ...generation.reasoning,
            mode: reasoning.reasoningMode,
            context: reasoning.reasoningContext,
            ...(persistent ? { experimental: { persistent: { deadline: persistent.deadline } } } : {}),
          },
        }
      : {}),
    context_management: management?.map((edit) => ({ type: edit.type, compact_threshold: edit.compactThreshold })),
    // Persistent reasoning requires OpenAI's hosted clock.
    tools: persistent ? [...(layout.tools ?? []), { type: "clock" as const }] : layout.tools,
    tool_choice: OpenResponses.lowerChoice(request, options, custom, (choice) =>
      lowerToolChoice(choice, request.tools, custom),
    ),
  }
})
// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 478–494 · upstream v2.6.6 bd15a6c ──
export const protocol = Protocol.make({
  id: ADAPTER,
  body: {
    from: fromRequest,
  },
  nativeKeys: [
    ...OpenResponses.nativeKeys,
    ...Object.keys(ReasoningOptions.fields),
    "contextManagement",
    "experimental",
  ],
  stream: ResponsesHostedTools.stream(adapter, HOSTED_TOOLS),
  supportsEffortUpdates,
  toolUpdates,
  namespaces: true,
  asyncTools: true,
})
