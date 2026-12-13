// ── excerpt · packages/core/src/session/affinity.ts lines 7–8 · upstream v2.5.1 d98c6c1 ──
export const get = (session: Pick<SessionSchema.Info, "id" | "parentID" | "fork">) =>
  session.parentID ?? session.fork?.sessionID ?? session.id
