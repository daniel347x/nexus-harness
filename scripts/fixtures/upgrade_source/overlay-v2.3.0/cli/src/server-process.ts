// ── excerpt · packages/cli/src/server-process.ts lines 49–49 · upstream v2.3.0 a6b15d3 ──
  const inherited = process.env.OPENCODE_PTY_HANDOFF
// ── excerpt · packages/cli/src/server-process.ts lines 54–54 · upstream v2.3.0 a6b15d3 ──
      : yield* Schema.decodeUnknownEffect(Schema.fromJsonString(PersistentPty.Handoff))(inherited).pipe(
// ── excerpt · packages/cli/src/server-process.ts lines 112–112 · upstream v2.3.0 a6b15d3 ──
          pty: { handoff },
