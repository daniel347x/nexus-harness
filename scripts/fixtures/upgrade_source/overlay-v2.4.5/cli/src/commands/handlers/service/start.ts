// ── excerpt · packages/cli/src/commands/handlers/service/start.ts lines 11–11 · upstream v2.4.5 891bb1b ──
    const transport = yield* Service.ensure(yield* ServiceConfig.options())
