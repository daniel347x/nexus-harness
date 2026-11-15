// ── excerpt · packages/core/src/tool/plugin/shell.ts lines 220–220 · upstream v2.3.0 a6b15d3 ──
        shell.handoffPrepared() ? Effect.void : shell.stop(info.id, "killed").pipe(Effect.ignore, Effect.asVoid),
// ── excerpt · packages/core/src/tool/plugin/shell.ts lines 464–464 · upstream v2.3.0 a6b15d3 ──
                      shell.handoffPrepared() ? Effect.void : jobs.cancel(job.id).pipe(Effect.ignore),
