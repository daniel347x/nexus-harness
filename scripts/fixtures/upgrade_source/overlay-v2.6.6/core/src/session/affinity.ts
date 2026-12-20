// ── excerpt · packages/core/src/session/affinity.ts lines 7–8 · upstream v2.6.6 bd15a6c ──
export const get = (session: Pick<SessionSchema.Info, "id" | "parentID" | "fork">) =>
  session.parentID ?? session.fork?.sessionID ?? session.id
