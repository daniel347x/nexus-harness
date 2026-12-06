// ── excerpt · packages/core/src/session/runner/publish-stream-event.ts lines 133–166 · upstream v2.4.5 891bb1b ──
  const startAssistant = Effect.fnUntraced(function* () {
    if (stepStarted) return assistantMessageID
    const snapshot = input.pendingSnapshot ? yield* input.pendingSnapshot : undefined
    // Check again after the await, so the check and the mark below never straddle a yield.
    if (stepStarted) return assistantMessageID
    stepStarted = true
    yield* bus.publish(SessionEvent.Step.Started, {
      sessionID: input.sessionID,
      agent: input.agent,
      model: input.model,
      assistantMessageID,
      snapshot,
      started: input.started,
    })
    return assistantMessageID
  })
  const currentAssistantMessageID = () =>
    stepStarted ? Effect.succeed(assistantMessageID) : Effect.die(new Error("Tool event before assistant step start"))
  const streamed = Effect.fnUntraced(function* () {
    yield* bus.publish(SessionEvent.Step.Streamed, {
      sessionID: input.sessionID,
      assistantMessageID: yield* startAssistant(),
    })
  })
  let firstTokenPublished = false
  const firstToken = Effect.fnUntraced(function* () {
    if (firstTokenPublished) return
    firstTokenPublished = true
    yield* bus.publish(SessionEvent.Step.FirstToken, {
      sessionID: input.sessionID,
      assistantMessageID: yield* startAssistant(),
    })
  })
  const native = (metadata: ProviderMetadata | undefined) => metadata?.[input.providerMetadataKey]
// ── excerpt · packages/core/src/session/runner/publish-stream-event.ts lines 252–282 · upstream v2.4.5 891bb1b ──
  const contentFragments = (
    name: string,
    events: typeof SessionEvent.Text | typeof SessionEvent.Reasoning,
    published?: (value: string) => void,
  ) =>
    fragments(
      name,
      (_id, value, ordinal, native) =>
        Effect.gen(function* () {
          yield* bus.publish(events.Ended, {
            sessionID: input.sessionID,
            assistantMessageID: yield* currentAssistantMessageID(),
            ordinal,
            text: value,
            native,
          })
        }),
      (_id, value, ordinal) =>
        Effect.gen(function* () {
          yield* bus.publish(events.Delta, {
            sessionID: input.sessionID,
            assistantMessageID: yield* currentAssistantMessageID(),
            ordinal,
            delta: value,
          })
          published?.(value)
        }),
      true,
    )
  const text = contentFragments("text", SessionEvent.Text, (value) => LiveText.append(assistantMessageID, value))
  const reasoning = contentFragments("reasoning", SessionEvent.Reasoning)
// ── excerpt · packages/core/src/session/runner/publish-stream-event.ts lines 311–344 · upstream v2.4.5 891bb1b ──
  const startToolInput = Effect.fnUntraced(function* (event: {
    readonly id: string
    readonly name: string
    readonly providerExecuted?: boolean
  }) {
    const open = tools.get(event.id)
    if (open) {
      if (open.name !== event.name)
        return yield* Effect.die(new Error(`Tool input name changed for ${event.id}: ${open.name} -> ${event.name}`))
      // A relay may repeat a block start before its input arrives. Ignore that duplicate so the
      // deltas that follow continue the open call; a start after input began is still an invariant error.
      if (!open.received && toolInput.has(event.id)) return open
      return yield* Effect.die(new Error(`Duplicate tool input start: ${event.id}`))
    }
    yield* startAssistant()
    const tool: ToolState = {
      name: event.name,
      called: false,
      settled: false,
      providerExecuted: event.providerExecuted === true,
    }
    tools.set(event.id, tool)
    yield* toolInput.start(event.id)
    yield* publishPendingDeltas()
    yield* bus.publish(SessionEvent.Tool.Input.Started, {
      sessionID: input.sessionID,
      assistantMessageID,
      id: event.id,
      name: event.name,
    })
    return tool
  })

  const endToolInput = Effect.fnUntraced(function* (
// ── excerpt · packages/core/src/session/runner/publish-stream-event.ts lines 428–447 · upstream v2.4.5 891bb1b ──
  const publishStepFailure = Effect.fnUntraced(function* (details?: {
    readonly cost?: Money.USD
    readonly tokens?: TokenUsage.Info
    readonly snapshot?: Snapshot.ID
    readonly files?: readonly RelativePath[]
  }) {
    if (stepFailure === undefined) return
    const assistantMessageID = yield* startAssistant()
    yield* bus.publish(SessionEvent.Step.Failed, {
      sessionID: input.sessionID,
      assistantMessageID,
      error: stepFailure,
      finish: stepSettlement?.finish === "content-filter" ? stepSettlement.finish : undefined,
      rawFinish: stepSettlement?.rawFinish,
      native: stepSettlement?.native,
      ...details,
    })
  })

  const failUnsettledTools = Effect.fn("SessionRunner.failUnsettledTools")(
// ── excerpt · packages/core/src/session/runner/publish-stream-event.ts lines 472–483 · upstream v2.4.5 891bb1b ──
      case "reasoning-start":
        outputStarted = true
        const startedReasoningOrdinal = yield* reasoning.start(event.id, native(event.providerMetadata))
        yield* publishPendingDeltas()
        yield* bus.publish(SessionEvent.Reasoning.Started, {
          sessionID: input.sessionID,
          assistantMessageID: yield* startAssistant(),
          ordinal: startedReasoningOrdinal,
          native: native(event.providerMetadata),
        })
        return
      case "reasoning-delta":
// ── excerpt · packages/core/src/session/runner/publish-stream-event.ts lines 510–529 · upstream v2.4.5 891bb1b ──
      case "tool-call": {
        outputStarted = true
        const tool = tools.get(event.id) ?? (yield* startToolInput(event))
        if (toolInput.has(event.id)) yield* endToolInput(event)
        if (tool.name !== event.name)
          return yield* Effect.die(new Error(`Tool call name changed for ${event.id}: ${tool.name} -> ${event.name}`))
        if (tool.called) return yield* Effect.die(new Error(`Duplicate tool call: ${event.id}`))
        tool.called = true
        tool.providerExecuted = event.providerExecuted === true
        yield* bus.publish(SessionEvent.Tool.Called, {
          sessionID: input.sessionID,
          assistantMessageID,
          id: event.id,
          input: asRecord(event.input),
          executed: tool.providerExecuted,
          native: native(event.providerMetadata),
        })
        return
      }
      case "tool-result": {
