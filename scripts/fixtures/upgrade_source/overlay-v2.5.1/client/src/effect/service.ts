// ── excerpt · packages/client/src/effect/service.ts lines 63–66 · upstream v2.5.1 d98c6c1 ──
    const env = yield* Effect.tryPromise(() => PtyHandoff.environment(options.file ?? fallback(), options.env))
    return yield* Effect.try({
      try: () => {
        return spawnServiceContender(command, args, env)
