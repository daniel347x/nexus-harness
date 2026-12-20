// ── excerpt · packages/core/src/persistent-pty/index.ts lines 353–353 · upstream v2.6.6 bd15a6c ──
        if (prepared) handoffExpiresAt = prepared.expiresAt
// ── excerpt · packages/core/src/persistent-pty/index.ts lines 492–492 · upstream v2.6.6 bd15a6c ──
        handoffPrepared: () => Date.now() < handoffExpiresAt,
