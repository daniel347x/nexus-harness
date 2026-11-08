// ── excerpt · packages/plugin/src/promise/plugin.ts lines 62–62 · upstream v2.2.6 dc2ffcf ──
export type Cleanup = () => Promise<void> | void
// ── excerpt · packages/plugin/src/promise/plugin.ts lines 66–66 · upstream v2.2.6 dc2ffcf ──
  readonly setup: (context: Context) => Promise<Cleanup | void> | Cleanup | void
