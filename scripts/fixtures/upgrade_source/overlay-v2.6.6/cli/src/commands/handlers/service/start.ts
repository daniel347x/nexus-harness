// ── excerpt · packages/cli/src/commands/handlers/service/start.ts lines 11–11 · upstream v2.6.6 bd15a6c ──
    const transport = yield* Service.ensure(yield* ServiceConfig.options())
