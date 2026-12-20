// ── excerpt · packages/plugin/src/promise/plugin.ts lines 70–70 · upstream v2.6.6 bd15a6c ──
export type Cleanup = () => Promise<void> | void
// ── excerpt · packages/plugin/src/promise/plugin.ts lines 74–74 · upstream v2.6.6 bd15a6c ──
  readonly setup: (context: Context) => Promise<Cleanup | void> | Cleanup | void
