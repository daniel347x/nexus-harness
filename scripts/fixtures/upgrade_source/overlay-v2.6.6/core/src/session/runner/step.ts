// ── excerpt · packages/core/src/session/runner/step.ts lines 19–19 · upstream v2.6.6 bd15a6c ──
import { createStreamEventPublisher } from "./publish-stream-event.js"
// ── excerpt · packages/core/src/session/runner/step.ts lines 97–107 · upstream v2.6.6 bd15a6c ──
    const metadataKey = input.model.model.api.metadataKey ?? input.model.model.provider
    const publisher = createStreamEventPublisher(bus, {
      sessionID: input.sessionID,
      assistantMessageID: input.assistantMessageID,
      agent: input.agent,
      model: input.model.ref,
      credentialID: input.model.credentialID,
      metadataKey,
      pendingSnapshot: Fiber.join(pendingStartSnapshot),
      started,
    })
// ── excerpt · packages/core/src/session/runner/step.ts lines 128–251 · upstream v2.6.6 bd15a6c ──
    const handingOff = () => input.handoffPrepared?.() === true
    const executeTool = (call: ToolCall, cancel: Cancel) => {
      if (input.lastStep && call.name !== input.endsTurnTool)
        return new Tool.Error({ message: "Tools are disabled on the last step." })
      return input.prepared.executeTool({
        sessionID: input.sessionID,
        agent: input.agent,
        messageID: input.assistantMessageID,
        call,
        progress: (update) => publisher.progress(call.id, update),
        cancel: cancel.effect,
      })
    }

    // Provider and tool fibers retain per-source order without a shared writer queue.
    // A local execution starts only after its Tool.Called publication completes.
    // Read to the end, not just the finish event, so the next request can reuse this response.
    // The span covers only the provider stream, so model time separates from tools, which run in this consumer.
    const providerStream = llm.stream(input.prepared.request, input.prepared.options).pipe(
      Stream.provideContext(input.prepared.context ?? Context.empty()),
      Stream.withSpan("LLM.stream", { attributes: modelAttributes }),
      Stream.runForEach((event) =>
        Effect.gen(function* () {
          if (publisher.providerFailed()) return
          // Wait here, where cancellation still works, rather than inside the uninterruptible publish.
          if (!publisher.hasStarted()) yield* Fiber.join(pendingStartSnapshot)
          yield* publisher.publish(event)
          if (firstOutputAt === undefined && publisher.outputStarted()) firstOutputAt = yield* Clock.currentTimeMillis
          if (event.type !== "tool-call" || event.providerExecuted) return
          const cancel = makeCancel()
          toolRuns.push({
            call: event,
            cancel,
            fiber: yield* Effect.uninterruptibleMask((restore) =>
              restore(executeTool(event, cancel)).pipe(
                Effect.flatMap(toolOutput.truncate),
                Effect.flatMap((outcome) => {
                  if (input.endsTurnTool !== undefined && event.name === input.endsTurnTool) endsTurn = true
                  return publisher.toolExecution(event.id, event.name, outcome)
                }),
                // A failed tool's message reaches the model like its output does, so it gets the same limits.
                Effect.catchTag("Tool.Error", (error) =>
                  toolOutput.truncate({ content: [{ type: "text", text: error.message }] }).pipe(
                    Effect.flatMap((bounded) =>
                      publisher.failTool(
                        event.id,
                        {
                          ...toSessionError(error),
                          message: bounded.content
                            .flatMap((item) => (item.type === "text" ? [item.text] : []))
                            .join("\n"),
                        },
                        error.metadata,
                      ),
                    ),
                    Effect.asVoid,
                  ),
                ),
              ),
            ).pipe(Effect.forkScoped),
          })
        }),
      ),
      Effect.ensuring(publisher.flush()),
    )

    // Keep the final tool and Step events uninterruptible, even when the work itself is cancelled.
    return yield* Effect.uninterruptibleMask((restore) =>
      Effect.gen(function* () {
        const stream = yield* restore(providerStream).pipe(Effect.exit)
        const streamFailure = Option.getOrUndefined(Exit.findErrorOption(stream))
        const streamDefect =
          Exit.isFailure(stream) && Cause.hasDies(stream.cause) ? Cause.squash(stream.cause) : undefined
        const streamInterrupted = Exit.hasInterrupts(stream)
        // Cancelled before the start snapshot existed: record nothing, as when the capture preceded the request.
        if (
          Exit.isFailure(stream) &&
          streamInterrupted &&
          !publisher.hasStarted() &&
          !pendingStartSnapshot.pollUnsafe()
        )
          return yield* Effect.failCause(stream.cause)
        if (publisher.hasStarted()) yield* publisher.streamed()
        if (streamInterrupted) yield* stopTools
        const fibers = toolRuns.map((run) => run.fiber)
        // Waiting for every tool hides a failure behind a sibling that keeps running, so a decline would leave the
        // step waiting for that sibling instead of stopping it. Watch for the first failure and stop the rest. During a
        // handoff an interrupt-only exit is not a failure: a tool that already saved its work ends that way, and
        // stopping its siblings would take them down mid-save. Outside one, it fails the step as it always has.
        const joined =
          fibers.length === 0
            ? yield* restore(Effect.succeed<Array<Exit.Exit<void, SessionModelRequest.InteractionError>>>([])).pipe(
                Effect.exit,
              )
            : yield* restore(
                Effect.raceAll([
                  Fiber.awaitAll(fibers),
                  Effect.raceAll(
                    fibers.map((fiber) =>
                      Fiber.await(fiber).pipe(
                        Effect.flatMap((exit) =>
                          Exit.isFailure(exit) && !(handingOff() && Cause.hasInterruptsOnly(exit.cause))
                            ? Effect.void
                            : Effect.never,
                        ),
                      ),
                    ),
                  ).pipe(Effect.andThen(stopTools), Effect.andThen(Fiber.awaitAll(fibers))),
                ]),
              ).pipe(Effect.exit)
        if (!streamInterrupted && Exit.isFailure(joined) && fibers.length > 0) yield* stopTools
        // Read each tool's exit once all have ended, so what they raised while stopping (a decline, a defect) counts.
        const exits = fibers.length === 0 ? [] : Exit.isSuccess(joined) ? joined.value : yield* Fiber.awaitAll(fibers)
        const tools = classifyToolExits(exits, toolRuns, Exit.hasInterrupts(joined), input.isLocationClosed())
        // A server handing its process daemon or Code Mode scripts over leaves the step as a crash would: unsettled
        // calls and no step end. The next server settles them when the Session resumes, and takes over the shell
        // commands still running for them. Any other interrupt settles the calls here.
        if (
          (streamInterrupted || tools.interrupted) &&
          tools.interactions.length === 0 &&
          input.interruption?.() !== "user" &&
          handingOff()
        )
          return yield* Effect.interrupt
// ── excerpt · packages/core/src/session/runner/step.ts lines 402–418 · upstream v2.6.6 bd15a6c ──
          if (record.finish && usage && !record.failure)
            yield* bus.publish(SessionEvent.Step.Ended, {
              sessionID: input.sessionID,
              assistantMessageID: yield* publisher.startAssistant(),
              finish: record.finish.finish,
              rawFinish: record.finish.rawFinish,
              native: record.finish.native,
              ...usage,
              snapshot,
              files,
            })
        }

        if (llmError && retry?.retry && tools.interactions.length === 0 && !tools.interrupted)
          return Outcome.Retry({ error: llmError, decision: retry, freshAssistant: true })

        if (Exit.isFailure(stream)) return yield* Effect.failCause(stream.cause)
