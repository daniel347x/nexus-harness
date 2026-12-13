// ── excerpt · packages/protocol/src/groups/persistent-pty.ts lines 72–73 · upstream v2.5.1 d98c6c1 ──
    HttpApiEndpoint.post("persistentPty.handoff", "/api/experimental/persistent-pty/handoff", {
      success: Schema.Struct({ handoff: Schema.NullOr(PersistentPty.Handoff) }),
