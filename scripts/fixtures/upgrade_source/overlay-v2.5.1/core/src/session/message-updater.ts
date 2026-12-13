// ── excerpt · packages/core/src/session/message-updater.ts lines 220–276 · upstream v2.5.1 d98c6c1 ──
    case "session.step.started":
      return Effect.gen(function* () {
        const existing = yield* adapter.getAssistant(event.data.assistantMessageID)
        if (existing) {
          yield* adapter.updateAssistant(
            produce(existing, (draft) => {
              draft.agent = event.data.agent
              draft.model = castDraft(event.data.model)
              draft.retry = undefined
              draft.error = undefined
              draft.finish = undefined
              draft.rawFinish = undefined
              draft.native = undefined
              draft.time.created = DateTime.makeUnsafe(event.data.started)
              draft.time.firstToken = undefined
              draft.time.streamed = undefined
              draft.time.completed = undefined
              if (event.data.snapshot) draft.snapshot = { ...draft.snapshot, start: event.data.snapshot }
            }),
          )
          return
        }
        const currentAssistant = yield* adapter.getCurrentAssistant()
        if (currentAssistant) {
          yield* adapter.updateAssistant(
            produce(currentAssistant, (draft) => {
              draft.retry = undefined
              draft.time.completed = created
            }),
          )
        }
        if (!currentAssistant) {
          // The retried attempt can start a fresh assistant after the previous one already failed.
          yield* clearCurrentRetry
        }
        yield* adapter.appendMessage(
          SessionMessage.Assistant.make({
            id: event.data.assistantMessageID,
            type: "assistant",
            agent: event.data.agent,
            model: event.data.model,
            metadata: event.metadata,
            time: { created: DateTime.makeUnsafe(event.data.started) },
            content: [],
            snapshot: event.data.snapshot ? { start: event.data.snapshot } : undefined,
          }),
        )
      })
    case "session.step.first-token":
      return updateOwnedAssistant(event.data.assistantMessageID, (draft) => {
        draft.time.firstToken = created
      })
    case "session.step.streamed":
      return updateOwnedAssistant(event.data.assistantMessageID, (draft) => {
        draft.time.streamed = created
      })
    case "session.step.ended":
