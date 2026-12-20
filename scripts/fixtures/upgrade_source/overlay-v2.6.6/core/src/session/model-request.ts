// ── excerpt · packages/core/src/session/model-request.ts lines 121–156 · upstream v2.6.6 bd15a6c ──
export const replay = (input: History) => {
  const metadataKey = input.model.model.api.metadataKey ?? input.model.model.provider
  return {
    metadataKey,
    // Hooks read each stored message's metadata on the messages built from it; `prepare` strips it before the request.
    messages: input.messages.flatMap((message) =>
      toLLMMessages([message], input.model.ref, metadataKey, input.attachmentPaths, input.model.credentialID).map(
        (item): SessionHookMessage.RequestMessage =>
          message.metadata === undefined || item.id !== message.id ? item : { ...item, metadata: message.metadata },
      ),
    ),
  }
}

export const baseTranscript = (
  input: History & {
    readonly agent: Agent.Info
    readonly tools: Tool.Snapshot
    readonly initial: ReadonlyArray<Instructions.Rendered>
  },
) => {
  return {
    ...replay(input),
    system: [
      SystemPart.make(
        input.agent.system
          ? input.agent.system
          : SessionSystemPrompt.make(input.tools.definitions.map((tool) => tool.name)),
      ),
      {
        ...SystemPart.make(Instructions.join(input.initial)),
        metadata: { experimental: { instructions: input.initial } },
      },
    ].filter((part) => part.text.length > 0),
  }
}
// ── excerpt · packages/core/src/session/model-request.ts lines 480–660 · upstream v2.6.6 bd15a6c ──
    const prepare = Effect.fn("SessionModelRequest.prepare")(function* <
      S extends SessionRequest & { tools?: Definitions },
    >(kind: SessionRequestKind, input: Input, shape: (draft: SessionRequest, tools: Definitions) => Effect.Effect<S>) {
      const session = input.session
      const model = input.model
      const scope = { sessionID: session.id, agent: input.agent, model: model.ref, kind }
      const tools = input.tools ?? {
        definitions: [],
        execute: () => new Tool.Error({ message: "Tools are not available for this request" }),
      }
      // Remember which tool each definition object came from. Hooks rename a tool by moving
      // its definition to a new key, so after the hook we find the tool by object identity.
      // Definitions are shared across steps and sessions, and hooks may edit schemas in place,
      // so each hook gets a deep copy.
      const given = new Map(
        tools.definitions.map(
          (t) => [{ description: t.description, input: JSON.parse(JSON.stringify(t.inputSchema)) }, t] as const,
        ),
      )
      // Hooks see messages in hook shape; with none to run, the history isn't converted at all.
      const converted = yield* hooks.has("session", kind === "primary" ? "context" : kind, model.ref.providerID)
      // Hooks see the default output limit and may change or remove it. Titles and generate keep the provider default,
      // because their reasoning is hard to budget.
      const shaped = yield* shape(
        {
          sessionID: session.id,
          model: model.ref,
          system: input.system,
          messages: converted ? input.messages.map(SessionHookMessage.toHook) : input.messages,
          options:
            kind === "primary"
              ? { maxTokens: outputLimit(model.limit, input.inputTokens, WINDOW_HEADROOM) }
              : kind === "compaction"
                ? { maxTokens: outputLimit(model.limit, input.inputTokens) }
                : {},
        },
        Object.fromEntries(Array.from(given, ([d, t]) => [t.name, d])),
      )
      // Match by identity first, then by key. Entries matching neither were invented by a
      // hook and are dropped. `t.name` stays the real name so execution can map renames back.
      const byName = new Map(tools.definitions.map((t) => [t.name, t]))
      const hooked = new Map(
        Object.entries(shaped.tools ?? {}).flatMap(([name, d]) => {
          const t = given.get(d) ?? byName.get(name)
          return t ? [[name, { ...t, description: d.description, inputSchema: d.input }] as const] : []
        }),
      )
      const fullCodeMode = flags !== undefined && (yield* flags.enabled("full_codemode"))
      const system =
        fullCodeMode && Array.from(hooked.values()).some((t) => t.name === "execute")
          ? replaceCodeModeParallel(shaped.system)
          : shaped.system
      const entries = Object.entries(shaped.options)
      const generation = Object.fromEntries(
        entries.filter(([k]) => Object.hasOwn(GenerationOptions.fields, k)),
      ) as GenerationOptionsFields
      const native = Object.fromEntries(entries.filter(([k]) => !Object.hasOwn(GenerationOptions.fields, k)))
      const affinity = SessionAffinity.get(session)
      const base = ai.request({
        model: model.model,
        http: {
          headers: {
            "x-opencode-session-id": session.id,
            ...(session.parentID ? { "x-opencode-parent-session-id": session.parentID } : {}),
            "x-session-affinity": affinity,
            "X-Session-Id": affinity,
            ...(session.parentID ? { "x-parent-session-id": session.parentID } : {}),
            "x-opencode-session": affinity,
          },
          fetch: model.fetch,
        },
        // TODO: Persist cache lineage so nested forks reuse the root session's cache key.
        affinity: /^ses_[0-9a-f]{64}$/.test(affinity) ? affinity.slice(4) : affinity,
        cache: model.cache?.ttl === undefined ? undefined : { ttl: model.cache.ttl },
        system,
        messages: boundMedia(
          unsupportedParts(
            // Strip the stored metadata hooks could read, so it never reaches the provider.
            (converted ? shaped.messages.map(SessionHookMessage.fromHook) : input.messages).map((message) => {
              const { metadata, ...rest } = message
              return metadata === undefined ? message : Message.make(rest)
            }),
            model.capabilities,
            model.model.provider,
            model.model.api.name,
          ),
          mediaLimits?.bounds(session.id, model),
        ),
        tools: Array.from(hooked, ([name, t]) => ({ ...t, name })),
        ...generation,
        native: Object.keys(native).length === 0 ? undefined : native,
      })

      const prepared = yield* provider(scope, session.projectID, base)
      // HTTP hooks wrap every HTTP request, including the WebSocket fallback path. The route decides
      // which transport actually carries the request, so both hook families are always offered.
      const interceptor: SessionModelTransport.Interceptor | undefined =
        input.webSocket === "session" && model.transport === "websocket"
          ? {
              handshake: (connect) =>
                hooks
                  .trigger("session", "experimental.ws.handshake", {
                    ...scope,
                    url: connect.url,
                    headers: connect.headers,
                  })
                  .pipe(Effect.map((event) => ({ url: event.url, headers: event.headers }))),
              send: (frame) =>
                hooks
                  .trigger("session", "experimental.ws.send", { ...scope, frame })
                  .pipe(Effect.map((event) => event.frame)),
              receive: (frame) =>
                hooks
                  .trigger("session", "experimental.ws.receive", { ...scope, frame })
                  .pipe(Effect.map((event) => event.frame)),
            }
          : undefined

      return {
        event: system === shaped.system ? shaped : { ...shaped, system },
        request: prepared.request,
        options: {
          ...prepared.options,
          ...(interceptor
            ? {
                webSocket: {
                  session: session.id,
                  idleTimeout: model.chunkTimeout ?? SessionModelTransport.IDLE_TIMEOUT_MS,
                },
              }
            : {}),
        },
        context: transport.context(interceptor),
        retry: (event: Parameters<Prepared["retry"]>[0]) =>
          hooks.trigger("session", "retry", event).pipe(Effect.asVoid),
        // Permission and question tools raise interaction errors as defects. Promise plugins
        // can also rethrow them wrapped in a Tool.Error.
        executeTool: (call: Parameters<Prepared["executeTool"]>[0]) =>
          tools.execute({ ...call, definitions: hooked }).pipe(
            Effect.catchCauseFilter(
              (cause) => {
                const interaction = cause.reasons
                  .map((r) => (Cause.isDieReason(r) ? r.defect : Cause.isFailReason(r) ? r.error.error : undefined))
                  .find(
                    (value): value is InteractionError =>
                      value instanceof Permission.DeclinedError ||
                      value instanceof Permission.CancelledError ||
                      value instanceof QuestionTool.CancelledError,
                  )
                return interaction ? Result.succeed(interaction) : Result.fail(cause)
              },
              (interaction) => Effect.fail(interaction),
            ),
          ),
      }
    })

    const provider: Interface["provider"] = Effect.fnUntraced(function* (scope, projectID, base) {
      const baseURL = base.model.api.baseURL
      const modelHook = yield* hooks.trigger("session", "model.request", {
        ...scope,
        baseURL,
        headers: {
          ...base.http?.headers,
          "User-Agent": App.useragent(app),
          "x-opencode-project": projectID,
          "x-opencode-client": app.name,
        },
      })
      const request = {
        ...base,
        model:
          modelHook.baseURL !== undefined && modelHook.baseURL !== baseURL
            ? { ...base.model, api: base.model.api.with({ baseURL: modelHook.baseURL }) }
            : base.model,
        http: { ...base.http, headers: Object.keys(modelHook.headers).length === 0 ? undefined : modelHook.headers },
      }
      const hasHttpHooks =
        (yield* hooks.has("session", "http.request", scope.model.providerID)) ||
        (yield* hooks.has("session", "http.response", scope.model.providerID))
      const http: StreamOptions["http"] = hasHttpHooks
