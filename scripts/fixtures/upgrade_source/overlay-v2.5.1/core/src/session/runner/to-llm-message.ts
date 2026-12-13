// ── excerpt · packages/core/src/session/runner/to-llm-message.ts lines 258–272 · upstream v2.5.1 d98c6c1 ──
const variantEffort = (variant: Model.VariantID | undefined) => {
  if (variant === undefined || variant === "default") return { effort: undefined }
  return EFFORT_VARIANTS.has(variant) ? { effort: variant } : undefined
}

const modelSwitched = (message: SessionMessage.ModelSelected, model: Model.Ref): Message[] => {
  const previous = message.previous
  if (previous === undefined) return []
  const same = (ref: Model.Ref) => ref.providerID === model.providerID && ref.id === model.id
  if (!same(message.model) || !same(previous)) return []
  const to = variantEffort(message.model.variant)
  const from = variantEffort(previous.variant)
  if (to === undefined || from === undefined) return []
  return [Message.effort({ effort: to.effort, previous: from.effort })]
}
// ── excerpt · packages/core/src/session/runner/to-llm-message.ts lines 279–280 · upstream v2.5.1 d98c6c1 ──
    case "model-switched":
      return modelSwitched(message, model)
