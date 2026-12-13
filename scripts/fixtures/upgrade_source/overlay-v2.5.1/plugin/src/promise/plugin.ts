// ── excerpt · packages/plugin/src/promise/plugin.ts lines 67–67 · upstream v2.5.1 d98c6c1 ──
export type Cleanup = () => Promise<void> | void
// ── excerpt · packages/plugin/src/promise/plugin.ts lines 71–71 · upstream v2.5.1 d98c6c1 ──
  readonly setup: (context: Context) => Promise<Cleanup | void> | Cleanup | void
