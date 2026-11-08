// ── excerpt · packages/protocol/src/groups/session.ts lines 220–221 · upstream v2.2.6 dc2ffcf ──
      HttpApiEndpoint.get("session.active", "/api/session/active", {
        success: Schema.Struct({ data: Schema.Record(Session.ID, SessionActive) }),
// ── excerpt · packages/protocol/src/groups/session.ts lines 227–227 · upstream v2.2.6 dc2ffcf ──
            "Retrieve foreground Session drains currently owned by this OpenCode process. Sessions absent from the result are inactive.",
// ── excerpt · packages/protocol/src/groups/session.ts lines 540–542 · upstream v2.2.6 dc2ffcf ──
      HttpApiEndpoint.get("session.inbox.list", "/api/session/:sessionID/inbox", {
        params: { sessionID: Session.ID },
        success: Schema.Struct({ data: Schema.Array(PublicInboxInfo) }),
