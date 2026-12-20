// ── excerpt · packages/cli/src/server-process.ts lines 49–49 · upstream v2.6.6 bd15a6c ──
  const inherited = process.env.OPENCODE_PTY_HANDOFF
// ── excerpt · packages/cli/src/server-process.ts lines 54–54 · upstream v2.6.6 bd15a6c ──
      : yield* Schema.decodeUnknownEffect(Schema.fromJsonString(PersistentPty.Handoff))(inherited).pipe(
// ── excerpt · packages/cli/src/server-process.ts lines 113–113 · upstream v2.6.6 bd15a6c ──
          pty: { handoff },
