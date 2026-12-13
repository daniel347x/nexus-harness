// ── excerpt · packages/cli/src/server-process.ts lines 49–49 · upstream v2.5.1 d98c6c1 ──
  const inherited = process.env.OPENCODE_PTY_HANDOFF
// ── excerpt · packages/cli/src/server-process.ts lines 54–54 · upstream v2.5.1 d98c6c1 ──
      : yield* Schema.decodeUnknownEffect(Schema.fromJsonString(PersistentPty.Handoff))(inherited).pipe(
// ── excerpt · packages/cli/src/server-process.ts lines 112–112 · upstream v2.5.1 d98c6c1 ──
          pty: { handoff },
