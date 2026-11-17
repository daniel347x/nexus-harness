// ── excerpt · packages/client/src/effect/service.ts lines 63–66 · upstream v2.3.0 a6b15d3 ──
    const env = yield* Effect.tryPromise(() => PtyHandoff.environment(options.file ?? fallback(), options.env))
    return yield* Effect.try({
      try: () => {
        return spawnServiceContender(command, args, env)
