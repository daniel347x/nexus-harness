// ── excerpt · packages/core/src/session/runner/to-llm-message.ts lines 335–350 · upstream v2.6.6 bd15a6c ──
const variantEffort = (variant: Model.VariantID | undefined, providerID: Model.Ref["providerID"]) => {
  if (variant === undefined || variant === "default") return { effort: undefined }
  if (providerID === "openai" && variant === "persistent") return { effort: "disabled" }
  return EFFORT_VARIANTS.has(variant) ? { effort: variant } : undefined
}

const modelSwitched = (message: SessionMessage.ModelSelected, model: Model.Ref): Message[] => {
  const previous = message.previous
  if (previous === undefined) return []
  const same = (ref: Model.Ref) => ref.providerID === model.providerID && ref.id === model.id
  if (!same(message.model) || !same(previous)) return []
  const to = variantEffort(message.model.variant, model.providerID)
  const from = variantEffort(previous.variant, model.providerID)
  if (to === undefined || from === undefined) return []
  return [Message.effort({ effort: to.effort, previous: from.effort })]
}
// ── excerpt · packages/core/src/session/runner/to-llm-message.ts lines 363–364 · upstream v2.6.6 bd15a6c ──
    case "model-switched":
      return modelSwitched(message, model)
