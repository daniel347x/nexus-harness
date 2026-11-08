// ── excerpt · packages/ai/src/route/client.ts lines 542–555 · upstream v2.2.6 dc2ffcf ──
const prepareRequest = (request: LLMRequest): LLMRequest => {
  const original = resolveRequestOptions(request)
  const sanitized = restoreClasses({ ...sanitizeSurrogates({ ...original, model: undefined }), model: original.model })
  // Deduplicate per sibling level; a tool and a namespace may share a name.
  const dedupe = (tools: LLMRequest["tools"]): LLMRequest["tools"] =>
    [...new Map(tools.map((tool) => [`${tool.type}:${tool.name}`, tool])).values()].map((tool) =>
      tool.type === "tool" ? tool : { ...tool, tools: dedupe(tool.tools) },
    )
  const resolved = applyCachePolicy(
    applyEffortUpdates({ ...sanitized, tools: ToolSchemaProjection.tools(dedupe(sanitized.tools), sanitized.model) }),
  )
  const headers = resolved.model.route.headers?.({ request: resolved })
  return headers === undefined ? resolved : { ...resolved, headers: { ...headers, ...resolved.headers } }
}
// ── excerpt · packages/ai/src/route/client.ts lines 565–592 · upstream v2.2.6 dc2ffcf ──
const compile = Effect.fn("LLM.compile")(function* (request: LLMRequest, options?: StreamOptions) {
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
  const resolved = prepareRequest(request)
  const route = resolved.model.route

  const body = yield* route.body.from(resolved)
  const prepared = yield* route.prepareTransport(body, resolved, options)

  return {
    request: resolved,
    route,
    body,
    prepared,
  }
})
