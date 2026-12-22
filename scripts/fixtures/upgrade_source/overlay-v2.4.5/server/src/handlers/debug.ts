// ── excerpt · packages/server/src/handlers/debug.ts lines 41–56 · upstream v2.4.5 891bb1b ──
        "debug.location",
        Effect.fnUntraced(function* () {
          const locations = Option.getOrThrow(yield* Effect.serviceOption(LocationServiceMap.Service))
          return yield* locations.keys
        }),
      )
      .handle(
        "debug.location.evict",
        Effect.fnUntraced(function* (ctx) {
          const locations = Option.getOrThrow(yield* Effect.serviceOption(LocationServiceMap.Service))
          yield* locations.invalidate(requestRef(ctx.request))
        }),
      )
  }),
