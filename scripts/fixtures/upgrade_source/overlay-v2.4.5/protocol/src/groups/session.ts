// ── excerpt · packages/protocol/src/groups/session.ts lines 265–266 · upstream v2.4.5 891bb1b ──
      HttpApiEndpoint.get("session.active", "/api/session/active", {
        success: Schema.Struct({ data: Schema.Record(Session.ID, SessionActive) }),
// ── excerpt · packages/protocol/src/groups/session.ts lines 272–272 · upstream v2.4.5 891bb1b ──
            "List the sessions whose agent is running right now in this server process. Sessions missing from the result are idle.",
// ── excerpt · packages/protocol/src/groups/session.ts lines 614–616 · upstream v2.4.5 891bb1b ──
      HttpApiEndpoint.get("session.inbox.list", "/api/session/:sessionID/inbox", {
        params: { sessionID: Session.ID },
        success: Schema.Struct({ data: Schema.Array(PublicInboxInfo) }),
