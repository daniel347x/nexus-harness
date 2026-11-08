// ── excerpt · packages/core/src/session/runner/to-llm-message.ts lines 210–224 · upstream v2.2.6 dc2ffcf ──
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
// ── excerpt · packages/core/src/session/runner/to-llm-message.ts lines 231–232 · upstream v2.2.6 dc2ffcf ──
    case "model-switched":
      return modelSwitched(message, model)
