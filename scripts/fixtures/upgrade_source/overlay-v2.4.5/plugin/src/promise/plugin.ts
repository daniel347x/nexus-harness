// ── excerpt · packages/plugin/src/promise/plugin.ts lines 67–67 · upstream v2.4.5 891bb1b ──
export type Cleanup = () => Promise<void> | void
// ── excerpt · packages/plugin/src/promise/plugin.ts lines 71–71 · upstream v2.4.5 891bb1b ──
  readonly setup: (context: Context) => Promise<Cleanup | void> | Cleanup | void
