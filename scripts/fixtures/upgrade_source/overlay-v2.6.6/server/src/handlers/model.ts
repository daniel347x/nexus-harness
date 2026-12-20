// ── excerpt · packages/server/src/handlers/model.ts lines 13–14 · upstream v2.6.6 bd15a6c ──
          const models = yield* Model.Service
          return yield* response(models.available(ctx.query.types))
