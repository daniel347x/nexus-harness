// ── excerpt · packages/ai/src/protocols/openai-freeform.ts lines 278–278 · upstream v2.6.6 bd15a6c ──
export const metadata = (itemId: string, custom: boolean) => (custom ? { itemId, custom: true } : { itemId })
