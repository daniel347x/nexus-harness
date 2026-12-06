// ── excerpt · packages/schema/src/persistent-pty.ts lines 19–24 · upstream v2.4.5 891bb1b ──
export const Handoff = Schema.Struct({
  directory: Schema.String,
  instanceID: Schema.String,
  ticket: Schema.String,
  expiresAt: Schema.Number,
}).annotate({ identifier: "PersistentPty.Handoff" })
