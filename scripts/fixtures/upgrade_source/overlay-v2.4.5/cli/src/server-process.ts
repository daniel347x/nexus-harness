// ── excerpt · packages/cli/src/server-process.ts lines 49–49 · upstream v2.4.5 891bb1b ──
  const inherited = process.env.OPENCODE_PTY_HANDOFF
// ── excerpt · packages/cli/src/server-process.ts lines 54–54 · upstream v2.4.5 891bb1b ──
      : yield* Schema.decodeUnknownEffect(Schema.fromJsonString(PersistentPty.Handoff))(inherited).pipe(
// ── excerpt · packages/cli/src/server-process.ts lines 112–112 · upstream v2.4.5 891bb1b ──
          pty: { handoff },
