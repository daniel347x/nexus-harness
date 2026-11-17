// ── excerpt · packages/cli/src/commands/handlers/service/start.ts lines 11–11 · upstream v2.3.0 a6b15d3 ──
    const transport = yield* Service.ensure(yield* ServiceConfig.options())
