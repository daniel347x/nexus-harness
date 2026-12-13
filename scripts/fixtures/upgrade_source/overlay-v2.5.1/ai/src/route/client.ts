// ── excerpt · packages/ai/src/route/client.ts lines 213–220 · upstream v2.5.1 d98c6c1 ──
const requireBaseURL = (request: LLMRequest): Effect.Effect<LLMRequest, AIError> =>
  request.model.api.baseURL !== undefined
    ? Effect.succeed(request)
    : Effect.fail(
        new AIError({ reason: new InvalidRequestError({ message: `${label(request.model)} needs a baseURL` }) }),
      )

/** Where a model whose base URL is read sends its requests. */
// ── excerpt · packages/ai/src/route/client.ts lines 337–354 · upstream v2.5.1 d98c6c1 ──
const prepareRequest = (request: LLMRequest): LLMRequest => {
  const original = resolveRequestOptions(request)
  const sanitized = restoreClasses({ ...sanitizeSurrogates({ ...original, model: undefined }), model: original.model })
  // Deduplicate per sibling level; a tool and a namespace may share a name.
  const dedupe = (tools: LLMRequest["tools"]): LLMRequest["tools"] =>
    [...new Map(tools.map((tool) => [`${tool.type}:${tool.name}`, tool])).values()].map((tool) =>
      tool.type === "tool" ? tool : { ...tool, tools: dedupe(tool.tools) },
    )
  const project = (tools: LLMRequest["tools"]) => ToolSchemaProjection.tools(dedupe(tools), sanitized.model)
  const updated = planToolUpdates(sanitized)
  const resolved = applyCachePolicy(
    applyEffortUpdates(mapToolUpdates({ ...updated, tools: project(updated.tools) }, project)),
  )
  const headers = internal(resolved.model.api).headers?.({ request: resolved })
  return headers === undefined
    ? resolved
    : { ...resolved, http: { ...resolved.http, headers: { ...headers, ...resolved.http?.headers } } }
}
// ── excerpt · packages/ai/src/route/client.ts lines 364–389 · upstream v2.5.1 d98c6c1 ──
export const compile = Effect.fn("LLM.compile")(function* (request: LLMRequest, options?: StreamOptions) {
  const references = request.messages.flatMap((message) =>
    message.content.flatMap((part) => {
      if (part.type === "media") {
        const source = part.media.source
        return source.type === "url" ? [source.url] : source.type === "ref" ? [source.id] : []
      }
      if (part.type !== "tool-result" || part.result.type !== "content") return []
      return part.result.value.flatMap((item) => (item.type === "file" ? [item.uri] : []))
    }),
  )
  if (references.some((reference) => /^\s*file:/i.test(reference)))
    return yield* ProviderShared.invalidRequest(
      "Local file references must be read with Media.file(path) before sending",
    )
  const forced = request.toolChoice?.type === "tool" ? request.toolChoice.name : undefined
  if (forced !== undefined && !forceableNames(request).has(forced))
    return yield* ProviderShared.invalidRequest(
      `Tool choice names "${forced}", which is not one of the request's tools`,
    )
  const resolved = prepareRequest(yield* requireBaseURL(request))
  const api = internal(resolved.model.api)
  const body = yield* api.protocol.body.from(resolved)
  const prepared = yield* prepareTransport(api, body, resolved, options)
  return { request: resolved, api, body, prepared }
})
