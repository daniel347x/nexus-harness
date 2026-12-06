// ── excerpt · packages/ai/src/protocols/openai-freeform.ts lines 278–278 · upstream v2.4.5 891bb1b ──
export const metadata = (itemId: string, custom: boolean) => (custom ? { itemId, custom: true } : { itemId })
