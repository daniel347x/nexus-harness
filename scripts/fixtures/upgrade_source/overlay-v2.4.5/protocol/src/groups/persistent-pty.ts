// ── excerpt · packages/protocol/src/groups/persistent-pty.ts lines 72–73 · upstream v2.4.5 891bb1b ──
    HttpApiEndpoint.post("persistentPty.handoff", "/api/experimental/persistent-pty/handoff", {
      success: Schema.Struct({ handoff: Schema.NullOr(PersistentPty.Handoff) }),
