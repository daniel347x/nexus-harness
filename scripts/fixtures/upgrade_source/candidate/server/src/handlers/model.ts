// ── excerpt · packages/server/src/handlers/model.ts lines 12–16 · upstream v2.2.6 dc2ffcf ──
        Effect.fn(function* (ctx) {
          yield* awaitPlugins
          const models = yield* Model.Service
          return yield* response(models.available(ctx.query.types))
        }),
