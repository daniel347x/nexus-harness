// ── excerpt · packages/core/src/shell.ts lines 189–189 · upstream v2.4.5 891bb1b ──
  const pty = yield* PersistentPty.Service
// ── excerpt · packages/core/src/shell.ts lines 999–999 · upstream v2.4.5 891bb1b ──
        handoffPrepared: (id) => daemonRuns?.get(id) !== undefined && daemon.handoffPrepared(),
