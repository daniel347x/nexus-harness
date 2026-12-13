// ── excerpt · packages/ai/src/protocols/openai-freeform.ts lines 278–278 · upstream v2.5.1 d98c6c1 ──
export const metadata = (itemId: string, custom: boolean) => (custom ? { itemId, custom: true } : { itemId })
