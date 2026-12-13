// ── excerpt · packages/protocol/src/groups/session.ts lines 266–267 · upstream v2.5.1 d98c6c1 ──
      HttpApiEndpoint.get("session.active", "/api/session/active", {
        success: Schema.Struct({ data: Schema.Record(Session.ID, SessionActive) }),
// ── excerpt · packages/protocol/src/groups/session.ts lines 273–273 · upstream v2.5.1 d98c6c1 ──
            "List the sessions whose agent is running right now in this server process. Sessions missing from the result are idle.",
// ── excerpt · packages/protocol/src/groups/session.ts lines 664–666 · upstream v2.5.1 d98c6c1 ──
      HttpApiEndpoint.get("session.inbox.list", "/api/session/:sessionID/inbox", {
        params: { sessionID: Session.ID },
        success: Schema.Struct({ data: Schema.Array(PublicInboxInfo) }),
