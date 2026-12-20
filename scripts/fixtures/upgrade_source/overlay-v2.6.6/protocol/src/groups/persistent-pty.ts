// ── excerpt · packages/protocol/src/groups/persistent-pty.ts lines 72–73 · upstream v2.6.6 bd15a6c ──
    HttpApiEndpoint.post("persistentPty.handoff", "/api/experimental/persistent-pty/handoff", {
      success: Schema.Struct({ handoff: Schema.NullOr(PersistentPty.Handoff) }),
