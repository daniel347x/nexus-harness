// ── excerpt · packages/core/src/tool.ts lines 239–339 · upstream v2.4.5 891bb1b ──
    const beforeExecute = (name: string, info: Tool.Info | undefined, input: unknown, context: Call) =>
      hooks.trigger("tool", "execute.before", {
        tool: name,
        ...(info === undefined ? {} : { info }),
        codemode: context.codemode === true,
        sessionID: context.sessionID,
        agent: context.agent,
        messageID: context.messageID,
        id: context.id,
        input,
      })

    // Reports a failed call through the plugin after hook, giving it the same normalized error a direct call gets.
    const fail = Effect.fnUntraced(function* (
      tool: Tool.Info,
      name: string,
      input: unknown,
      context: Call,
      failure: Tool.Error,
    ): Effect.fn.Return<never, Tool.Error> {
      const afterEvent: PluginHooks.Domains["tool"]["execute.after"] = {
        tool: name,
        info: tool,
        codemode: context.codemode === true,
        sessionID: context.sessionID,
        agent: context.agent,
        messageID: context.messageID,
        id: context.id,
        input,
        status: "error",
        error: failure,
      }
      yield* hooks.trigger("tool", "execute.after", afterEvent)
      return yield* normalizeToolError(afterEvent.error)
    })

    // Settles a call once its result is known: the plugin after hook and image normalization. A durable call's
    // `wait` settles here too, since it may finish in another process.
    const complete = Effect.fnUntraced(function* (
      tool: Tool.Info,
      name: string,
      input: unknown,
      context: Call,
      execution: Result.Result<NormalizedResult, Tool.Error>,
    ) {
      const base = {
        tool: name,
        info: tool,
        codemode: context.codemode === true,
        sessionID: context.sessionID,
        agent: context.agent,
        messageID: context.messageID,
        id: context.id,
        input,
      }
      if (Result.isFailure(execution)) return yield* fail(tool, name, input, context, execution.failure)
      const afterEvent: PluginHooks.Domains["tool"]["execute.after"] = {
        ...base,
        status: "completed",
        result: {
          ...(execution.success.output === undefined ? {} : { output: execution.success.output }),
          content: execution.success.content,
          ...(execution.success.metadata === undefined ? {} : { metadata: execution.success.metadata }),
        },
      }
      yield* hooks.trigger("tool", "execute.after", afterEvent)
      const afterContent = yield* normalizeImages(normalizeContent(afterEvent.result.content, afterEvent.result.output))
      return {
        ...(afterEvent.result.output === undefined ? {} : { output: afterEvent.result.output }),
        content: afterContent,
        ...(afterEvent.result.metadata === undefined ? {} : { metadata: afterEvent.result.metadata }),
      }
    })

    const executeTool = Effect.fn("Tool.execute")(function* (
      tool: Tool.Info,
      name: string,
      input: unknown,
      context: Call,
      reachable: ReadonlyMap<string, Tool.Info>,
    ) {
      yield* Effect.annotateCurrentSpan({
        "gen_ai.tool.name": name,
        "gen_ai.tool.call.id": context.id,
        "session.id": context.sessionID,
        "gen_ai.agent.name": context.agent,
      })
      const { handoff, nested, ...rest } = context
      const phases = Tool.durablePhases(tool.execute)
      // A direct durable call runs its phases here, to save its data on the running part for a restarted server to
      // wait on. Nested and Code Mode calls, and every call without full_codemode, run the durable execute itself,
      // which cancels on any failure.
      const runnable =
        phases === undefined || context.codemode === true || nested === true || !flags.current().full_codemode.enabled
          ? tool
          : { ...tool, execute: (decoded: unknown, call: Tool.Context) => runDurable(phases, decoded, call, handoff) }
      const execution = yield* execute(runnable, input, { ...rest, tool: calls(reachable, context) }).pipe(
        Effect.map((value) => Result.succeed(value)),
        Effect.catchTag("Tool.Error", (failure) => Effect.succeed(Result.fail(failure))),
      )
      return yield* complete(tool, name, input, context, execution)
// ── excerpt · packages/core/src/tool.ts lines 740–775 · upstream v2.4.5 891bb1b ──
              const event = yield* beforeExecute(input.call.name, initial, input.call.input, context)
              const requested = input.definitions?.get(event.tool)
              // Preserve session context removal and alias resolution, now after the repair hook.
              if (!requested && input.definitions && (direct.has(event.tool) || codemode?.tool.name === event.tool))
                return yield* new Tool.Error({ message: `Tool is not available for this request: ${event.tool}` })
              const name = requested?.name ?? event.tool
              // A tool this request only offers inside Code Mode, called by the model at the top level or renamed there by
              // a plugin, runs as a Code Mode call when the request offered execute.
              const found =
                codemode &&
                name !== "execute" &&
                !direct.has(name) &&
                (!input.definitions || Array.from(input.definitions.values()).some((item) => item.name === "execute"))
                  ? CodeModeTool.find(codemode.inventory, name)
                  : undefined
              if (codemode && (name === "execute" || found)) {
                // Like an execute program, it moves to the background when it runs long.
                const run = (ctx: Tool.Context) =>
                  (found
                    ? executeTool(found.registration, found.id, event.input, { ...ctx, codemode: true }, reachable)
                    : executeTool(codemode.tool, name, event.input, ctx, reachable)
                  ).pipe(Effect.provideService(CodeModeSnapshots.Service, snapshots))
                const background = yield* CodeModeJob.Current
                if (!background) return yield* run(context)
                if (found) return yield* background(context, run)
                // Decoded as the tool will and prepared before a job starts, so bad code fails on this call.
                const call: Option.Option<CodeMode.Input & CodeModeJob.Options> = Schema.decodeUnknownOption(
                  codemode.tool.input,
                )(event.input)
                if (Option.isNone(call) || !CodeModeTool.prepare(call.value.code).ok) return yield* run(context)
                return yield* background(context, run, mode.full ? call.value : undefined)
              }
              const tool = direct.get(name)
              if (tool) return yield* executeTool(tool, name, event.input, context, reachable)
              return yield* new Tool.Error({
                message: `No tool named "${name}" is currently available. Please use a tool from the available tool list.`,
// ── excerpt · packages/core/src/tool.ts lines 912–922 · upstream v2.4.5 891bb1b ──
function normalizeToolError(error: unknown): Tool.Error {
  if (error instanceof Tool.Error) return error
  if (isRecord(error) && typeof error.message === "string") {
    return new Tool.Error({
      message: error.message,
      ...(error.error === undefined ? {} : { error: error.error }),
      ...(isRecord(error.metadata) ? { metadata: error.metadata } : {}),
    })
  }
  return new Tool.Error({ message: error instanceof globalThis.Error ? error.message : String(error) })
}
