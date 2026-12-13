// ── excerpt · packages/core/src/persistent-pty/index.ts lines 353–353 · upstream v2.5.1 d98c6c1 ──
        if (prepared) handoffExpiresAt = prepared.expiresAt
// ── excerpt · packages/core/src/persistent-pty/index.ts lines 492–492 · upstream v2.5.1 d98c6c1 ──
        handoffPrepared: () => Date.now() < handoffExpiresAt,
