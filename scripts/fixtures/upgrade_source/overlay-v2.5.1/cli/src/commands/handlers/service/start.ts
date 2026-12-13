// ── excerpt · packages/cli/src/commands/handlers/service/start.ts lines 11–11 · upstream v2.5.1 d98c6c1 ──
    const transport = yield* Service.ensure(yield* ServiceConfig.options())
