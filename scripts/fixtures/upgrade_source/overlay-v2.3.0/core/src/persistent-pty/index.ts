// ── excerpt · packages/core/src/persistent-pty/index.ts lines 382–382 · upstream v2.3.0 a6b15d3 ──
        if (prepared) handoffExpiresAt = prepared.expiresAt
// ── excerpt · packages/core/src/persistent-pty/index.ts lines 528–528 · upstream v2.3.0 a6b15d3 ──
        handoffPrepared: () => Date.now() < handoffExpiresAt,
