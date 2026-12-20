// ── excerpt · packages/schema/src/persistent-pty.ts lines 19–24 · upstream v2.6.6 bd15a6c ──
export const Handoff = Schema.Struct({
  directory: Schema.String,
  instanceID: Schema.String,
  ticket: Schema.String,
  expiresAt: Schema.Number,
}).annotate({ identifier: "PersistentPty.Handoff" })
