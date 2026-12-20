// ── excerpt · packages/server/src/handlers/debug.ts lines 41–48 · upstream v2.6.6 bd15a6c ──
        "debug.location",
        Effect.fnUntraced(function* () {
          const locations = Option.getOrThrow(yield* Effect.serviceOption(LocationServiceMap.Service))
          return yield* locations.keys
        }),
      )
      .handle(
        "debug.location.evict",
