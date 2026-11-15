// ── excerpt · packages/protocol/src/groups/persistent-pty.ts lines 69–70 · upstream v2.3.0 a6b15d3 ──
    HttpApiEndpoint.post("persistentPty.handoff", "/api/experimental/persistent-pty/handoff", {
      success: Schema.Struct({ handoff: Schema.NullOr(PersistentPty.Handoff) }),
