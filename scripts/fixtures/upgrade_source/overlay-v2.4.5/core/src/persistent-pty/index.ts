// ── excerpt · packages/core/src/persistent-pty/index.ts lines 353–353 · upstream v2.4.5 891bb1b ──
        if (prepared) handoffExpiresAt = prepared.expiresAt
// ── excerpt · packages/core/src/persistent-pty/index.ts lines 492–492 · upstream v2.4.5 891bb1b ──
        handoffPrepared: () => Date.now() < handoffExpiresAt,
