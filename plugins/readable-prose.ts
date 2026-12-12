/** Writer-side request controls only: no HTTP hook, response reader, formatter or gate. */
import { loadModelsCatalog, loadPromptRules } from "./companion-schema.ts"

// config/prompt_rules.json is the one home of the rule and its reminder; it carries no model match.
const _proseRules = loadPromptRules().readable_prose
export const READABLE_PROSE_RULE = _proseRules.rule
export const READABLE_PROSE_REMINDER = _proseRules.reminder

const proseMatch = loadModelsCatalog().gpt_readable_prose
export const GPT_FAMILIES = new Set(proseMatch.families)
export const GPT_MODEL_IDS = new Set(proseMatch.model_ids)
const catalogFamilies = new Map()

// @beacon[
//   id=opc-prose@isGptModel,
//   slice_labels=opc-basic,opc-agents-prompts,opc-proxy-plugins,
//   kind=ast,
//   comment=Decides GPT prose membership from the shared models catalog provider families and exact ids, using typed live OpenCode family metadata when present and never an id-prefix guess or a duplicate inline match table.,
// ]
/** Decide GPT membership from the configured provider and typed family, or configured exact ids when family metadata is absent. @param {any} model */
export function isGptModel(model) {
  if (model?.providerID !== proseMatch.provider_id) return false
  if (typeof model.family === "string" && model.family) return GPT_FAMILIES.has(model.family)
  const known = catalogFamilies.get(model.id) ?? catalogFamilies.get(model.modelID)
  if (typeof known === "string" && known) return GPT_FAMILIES.has(known)
  return GPT_MODEL_IDS.has(model.id) || GPT_MODEL_IDS.has(model.modelID)
}

/** Populate the configured provider's model-to-family map from OpenCode's catalog. @param {any} response */
function loadCatalogFamilies(response) {
  const models = response && typeof response === "object" && "data" in response ? response.data : response
  if (!Array.isArray(models)) return
  catalogFamilies.clear()
  for (const item of models) {
    if (item?.providerID !== proseMatch.provider_id || typeof item.family !== "string" || !item.family) continue
    if (typeof item.id === "string" && item.id) catalogFamilies.set(item.id, item.family)
    if (typeof item.modelID === "string" && item.modelID && !catalogFamilies.has(item.modelID)) {
      catalogFamilies.set(item.modelID, item.family)
    }
  }
}

// @beacon[
//   id=opc-prose@applyReadableProse,
//   slice_labels=opc-basic,opc-proxy-plugins,
//   kind=ast,
//   comment=Adds the tested strong GPT spacing rule and an idempotent late user reminder before the latest user turn for OpenAI models in GPT catalog families; copies prepared arrays without changing original message content tools options or persisted history.,
// ]
/** Add draft spacing checks and the late reminder to a prepared GPT request. @param {any} event */
export function applyReadableProse(event) {
  if (!isGptModel(event.model)) return
  if (!Array.isArray(event.system)) return
  if (!event.system.some(part => part?.type === "text" && part.text === READABLE_PROSE_RULE)) {
    event.system = [...event.system, { type: "text", text: READABLE_PROSE_RULE }]
  }
  if (!Array.isArray(event.messages)) return
  let lastUser = event.messages.length - 1
  while (lastUser >= 0 && event.messages[lastUser]?.role !== "user") lastUser--
  if (lastUser < 0) return
  const previous = event.messages[lastUser - 1]
  if (previous?.role === "user" && previous.content?.length === 1 &&
      previous.content[0]?.type === "text" && previous.content[0].text === READABLE_PROSE_REMINDER) return
  // Match the tested separate user reminder; never edit or persist history parts.
  event.messages = [...event.messages.slice(0, lastUser),
    { role: "user", content: [{ type: "text", text: READABLE_PROSE_REMINDER }] },
    ...event.messages.slice(lastUser)]
}

/** Set GPT primary prose verbosity without mutating the shared option baseline. @param {any} event */
export function applyGptVerbosity(event) {
  if (!isGptModel(event.model)) return
  if (event.options?.textVerbosity === "medium") return
  event.options = { ...event.options, textVerbosity: "medium" }
}

// @beacon[
//   id=opc-prose@ReadableProsePlugin,
//   slice_labels=opc-basic,opc-agents-prompts,opc-proxy-plugins,
//   kind=ast,
//   comment=Loads rule and reminder from config/prompt_rules.json and GPT membership from config/models.json through companion-schema, enriches typed families at setup, and installs the tested strong GPT spacing instruction, late user reminder, and medium verbosity on primary context requests; preserves original history, tool bytes, response ownership and authority over other records.,
// ]
const ReadableProsePlugin = {
  id: "opencode-companion.readable-prose",
  async setup(ctx) {
    try {
      if (typeof ctx?.model?.list === "function") loadCatalogFamilies(await ctx.model.list())
    } catch { /* Configured exact model ids still apply when live family metadata is unavailable. */ }
    await ctx.session.hook("context", applyReadableProse, { providerID: proseMatch.provider_id })
    await ctx.session.hook("context", applyGptVerbosity, { providerID: proseMatch.provider_id })
  },
}

export default ReadableProsePlugin
