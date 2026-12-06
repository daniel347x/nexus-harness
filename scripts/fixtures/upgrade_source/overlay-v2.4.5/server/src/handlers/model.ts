// ── excerpt · packages/server/src/handlers/model.ts lines 12–15 · upstream v2.4.5 891bb1b ──
        Effect.fnUntraced(function* (ctx) {
          const models = yield* Model.Service
          return yield* response(models.available(ctx.query.types))
        }),
