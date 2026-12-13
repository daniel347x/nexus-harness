// ── excerpt · packages/core/src/shell.ts lines 195–195 · upstream v2.5.1 d98c6c1 ──
  const pty = yield* PersistentPty.Service
// ── excerpt · packages/core/src/shell.ts lines 1079–1079 · upstream v2.5.1 d98c6c1 ──
        handoffPrepared: (id) => daemonRuns?.get(id) !== undefined && daemon.handoffPrepared(),
