// ── excerpt · packages/protocol/src/groups/session.ts lines 267–268 · upstream v2.6.6 bd15a6c ──
      HttpApiEndpoint.get("session.active", "/api/session/active", {
        success: Schema.Struct({ data: Schema.Record(Session.ID, SessionActive) }),
// ── excerpt · packages/protocol/src/groups/session.ts lines 274–274 · upstream v2.6.6 bd15a6c ──
            "List the sessions whose agent is running right now in this server process. Sessions missing from the result are idle.",
// ── excerpt · packages/protocol/src/groups/session.ts lines 708–710 · upstream v2.6.6 bd15a6c ──
      HttpApiEndpoint.get("session.inbox.list", "/api/session/:sessionID/inbox", {
        params: { sessionID: Session.ID },
        success: Schema.Struct({ data: Schema.Array(PublicInboxInfo) }),
