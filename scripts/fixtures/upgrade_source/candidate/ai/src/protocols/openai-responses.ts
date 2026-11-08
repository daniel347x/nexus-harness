// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 166–174 · upstream v2.2.6 dc2ffcf ──
const supportsEffortUpdates = (request: LLMRequest) => {
  if (request.providerOptions?.contextManagement !== undefined) return false
  if (request.providerOptions?.reasoningMode === "pro") return false
  if (Schema.is(Schema.Struct({ mode: Schema.Literal("pro") }))(request.http?.body?.reasoning)) return false
  const override = request.model.capabilities?.reasoning?.updates
  if (override !== undefined) return override
  const match = /(?:^|\/)gpt-(\d+)(?:\.\d+)?(?:-|$)/i.exec(request.model.id)
  return match !== null && Number(match[1]) >= 6
}
// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 239–269 · upstream v2.2.6 dc2ffcf ──
const fromRequest = Effect.fn("OpenAIResponses.fromRequest")(function* (request: LLMRequest) {
  const management = yield* ProviderShared.validateWith(
    Schema.decodeUnknownEffect(Schema.UndefinedOr(ContextManagement)),
  )(request.providerOptions?.contextManagement)
  const options = OpenResponsesOptions.resolve(request)
  const reasoning = Schema.decodeUnknownSync(ReasoningOptions)(request.providerOptions ?? {})
  const updates = resolveEffortUpdates(request, options.reasoningEffort)
  const generation = OpenResponses.lowerGeneration(request, { ...options, reasoningEffort: updates.effort })
  const custom = OpenAIFreeform.tools(request)
  return {
    ...(yield* OpenResponses.lowerConversation(updates.request, adapter)),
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
    tools: request.tools.length === 0 ? undefined : yield* lowerTools(request),
    tool_choice:
      request.tools.length === 0
        ? undefined
        : (OpenResponses.allowedToolChoice(options, custom) ??
          (request.toolChoice ? yield* lowerToolChoice(request.toolChoice, request.tools, custom) : undefined)),
  }
})
// ── excerpt · packages/ai/src/protocols/openai-responses.ts lines 324–337 · upstream v2.2.6 dc2ffcf ──
export const protocol = Protocol.make({
  id: ADAPTER,
  body: {
    schema: OpenAIResponsesBody,
    from: fromRequest,
  },
  stream: ResponsesHostedTools.stream(adapter, HOSTED_TOOLS, (state, event) => {
    if (event.type !== "response.reasoning_text.delta") return undefined
    return event.item_id !== undefined
      ? Effect.succeed(OpenResponses.onReasoningDelta(state, event, event.item_id))
      : ProviderShared.eventError(ADAPTER, `${event.type} is missing item_id`)
  }),
  supportsEffortUpdates,
})
