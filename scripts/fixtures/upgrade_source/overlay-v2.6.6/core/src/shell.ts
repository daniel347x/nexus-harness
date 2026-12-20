// ── excerpt · packages/core/src/shell.ts lines 213–213 · upstream v2.6.6 bd15a6c ──
  const pty = yield* PersistentPty.Service
// ── excerpt · packages/core/src/shell.ts lines 1104–1104 · upstream v2.6.6 bd15a6c ──
        handoffPrepared: (id) => daemonRuns?.get(id) !== undefined && daemon.handoffPrepared(),
