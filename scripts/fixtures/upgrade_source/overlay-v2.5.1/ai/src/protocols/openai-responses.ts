// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 132–140 · upstream v2.5.1 d98c6c1 ──
const supportsEffortUpdates = (request: LLMRequest) => {
  if (request.native?.contextManagement !== undefined) return false
  if (request.native?.reasoningMode === "pro") return false
  if (Schema.is(Schema.Struct({ mode: Schema.Literal("pro") }))(request.http?.body?.reasoning)) return false
  const override = request.model.capabilities?.reasoning?.updates
  if (override !== undefined) return override
  const match = /(?:^|\/)gpt-(\d+)(?:\.\d+)?(?:-|$)/i.exec(request.model.id)
  return match !== null && Number(match[1]) >= 6
}
// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 272–310 · upstream v2.5.1 d98c6c1 ──
const fromRequest = Effect.fn("OpenAIResponses.fromRequest")(function* (
  request: LLMRequest,
): Effect.fn.Return<OpenAIResponsesBody, AIError> {
  const management = yield* ProviderShared.validateWith(
    Schema.decodeUnknownEffect(Schema.UndefinedOr(ContextManagement)),
  )(request.native?.contextManagement)
  const options = OpenResponsesOptions.resolve(request)
  const reasoning = Schema.decodeUnknownSync(ReasoningOptions)(request.native ?? {})
  const updates = resolveEffortUpdates(request, options.reasoningEffort)
  const generation = OpenResponses.lowerGeneration(request, { ...options, reasoningEffort: updates.effort })
  const custom = OpenAIFreeform.tools(request)
  const layout = yield* lowerToolLayout(request, custom)
  const conversation = yield* OpenResponses.lowerConversation(updates.request, {
    ...adapter,
    lowerToolChanges: toolChangeLowering(layout.head.length > 0, custom),
  })
  return {
    model: conversation.model,
    input: [...layout.head, ...conversation.input],
    ...generation,
    ...Cache.openAIRequestTTL(requestTTL(request)),
    ...(generation.reasoning || reasoning.reasoningMode || reasoning.reasoningContext
      ? {
          reasoning: {
            ...generation.reasoning,
            mode: reasoning.reasoningMode,
            context: reasoning.reasoningContext,
          },
        }
      : {}),
    context_management: management?.map((edit) => ({ type: edit.type, compact_threshold: edit.compactThreshold })),
    tools: layout.tools,
    tool_choice:
      request.tools.length === 0 && !addsTools(request)
        ? undefined
        : (OpenResponses.allowedToolChoice(options, custom) ??
          (request.toolChoice ? lowerToolChoice(request.toolChoice, request.tools, custom) : undefined)),
  }
})
// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 364–378 · upstream v2.5.1 d98c6c1 ──
export const protocol = Protocol.make({
  id: ADAPTER,
  body: {
    from: fromRequest,
  },
  stream: ResponsesHostedTools.stream(adapter, HOSTED_TOOLS, (state, event) => {
    if (event.type !== "response.reasoning_text.delta") return undefined
    return event.item_id !== undefined
      ? Effect.succeed(OpenResponses.onReasoningDelta(state, event, event.item_id))
      : ProviderShared.eventError(ADAPTER, `${event.type} is missing item_id`)
  }),
  supportsEffortUpdates,
  toolUpdates,
  namespaces: true,
})
