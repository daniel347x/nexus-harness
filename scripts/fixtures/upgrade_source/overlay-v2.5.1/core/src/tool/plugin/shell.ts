// ── excerpt · packages/core/src/tool/plugin/shell.ts lines 278–280 · upstream v2.5.1 d98c6c1 ──
        shell.handoffPrepared(info.id)
          ? Effect.void
          : shell.stop(info.id, "killed").pipe(Effect.ignore, Effect.andThen(releasing)),
// ── excerpt · packages/core/src/tool/plugin/shell.ts lines 756–782 · upstream v2.5.1 d98c6c1 ──
    const cancel = (data: Data) =>
      Effect.gen(function* () {
        yield* release(data.shellID)
        if (!Schema.is(ID)(data.shellID)) return
        // A handed-over daemon command is resumed by the next server, which still needs the finished command.
        if (!data.automation && shell.handoffPrepared(data.shellID)) return
        // The call is over without reading a result, so nothing needs the shell kept.
        yield* shell.release(data.shellID).pipe(Effect.ignore)
        if (data.automation) return yield* shell.stop(data.shellID, "killed").pipe(Effect.ignore)
        // The job is the shell's ID. Without it here, as after a resume in another process, stop the shell itself.
        const job = yield* jobs.cancel(data.shellID).pipe(Effect.orElseSucceed(() => undefined))
        if (job === undefined) yield* shell.stop(data.shellID, "killed").pipe(Effect.ignore)
      })

    // The JSON a durable call saves; a resumed one is checked before it is trusted.
    const decodeData = Schema.decodeUnknownOption(DurableData)
    const execute = Tool.durable<typeof Input.Type | typeof CodeModeInput.Type, typeof StructuredOutput, Data>({
      start,
      wait: (data, context) =>
        Option.match(decodeData(data), {
          onNone: () => Effect.fail(new Tool.Error({ message: "The durable shell call has no shell ID." })),
          onSome: (data) => wait(data, context),
        }),
      cancel: (data, _context) =>
        Option.match(decodeData(data), {
          onNone: () => Effect.void,
          onSome: cancel,
