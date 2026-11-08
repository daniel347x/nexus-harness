// ── excerpt · packages/ai/src/protocols/openai-freeform.ts lines 85–85 · upstream v2.2.6 dc2ffcf ──
export const metadata = (itemId: string, custom: boolean) => (custom ? { itemId, custom: true } : { itemId })
