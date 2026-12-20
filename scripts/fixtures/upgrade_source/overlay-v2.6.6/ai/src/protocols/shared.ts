// ── excerpt · packages/ai/src/protocols/shared.ts lines 129–134 · upstream v2.6.6 bd15a6c ──
export const promptCacheKey = (request: LLMRequest): string | undefined => {
  if (!sendsPromptCacheKey(request) || request.affinity === undefined) return undefined
  const chars = Array.from(request.affinity)
  if (chars.length <= OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH) return request.affinity
  return chars.slice(0, OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH).join("")
}
