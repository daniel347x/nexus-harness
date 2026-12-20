// ── excerpt · packages/ai/src/api-internal.ts lines 63–68 · upstream v2.6.6 bd15a6c ──
export const httpApi = (model: {
  readonly api: Api.LanguageApi<string, NativeOptions, Api.CompactionCapability | undefined>
}) => {
  const api = internal(model.api)
  return isCustom(api) ? undefined : api
}
