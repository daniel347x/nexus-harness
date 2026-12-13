// ── excerpt · packages/server/src/handlers/model.ts lines 12–15 · upstream v2.5.1 d98c6c1 ──
        Effect.fnUntraced(function* (ctx) {
          const models = yield* Model.Service
          return yield* response(models.available(ctx.query.types))
        }),
