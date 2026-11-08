// ── excerpt · packages/server/src/handlers/debug.ts lines 41–48 · upstream v2.2.6 dc2ffcf ──
        "debug.location",
        Effect.fn(function* () {
          const locations = Option.getOrThrow(yield* Effect.serviceOption(LocationServiceMap.Service))
          return Array.from(yield* RcMap.keys(locations.rcMap))
        }),
      )
      .handle(
        "debug.location.evict",
