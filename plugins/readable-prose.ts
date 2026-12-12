/** Writer-side request controls only: no HTTP hook, response reader, formatter or gate. */
export const READABLE_PROSE_RULE = "Dan reads the actual technical notes. WORD SPACING IS REQUIRED in every emitted natural-language value, including tool arguments, titles, technical status, evidence, handoffs and YAML or JSON strings. Write one word at a time with an ordinary ASCII space between adjacent words. Never concatenate two prose words, a word and a number, or a word and a citation. Prose is not an identifier: status and handoff values must be complete normally spaced phrases. Shorten by choosing fewer words, never by removing spaces. When carrying old facts forward, restate them with normal spacing; a full replacement note is all new output, even where its facts are unchanged. Defective examples: `Checkedthecurrentbranchandpushedthefix`, `Therearenoremainingcontractitems`, `at20:51` and `commit2b2b633`. Correct forms: \"Checked the current branch and pushed the fix\", \"There are no remaining contract items\", \"at 20:51\" and \"commit 2b2b633\". Before sending each prose write, perform a WORD BOUNDARY AUDIT: scan every line and every quoted human-language scalar; inspect each uninterrupted letter run longer than 20 characters and each word-number or word-citation boundary; split any fused prose into its intended words. This is a draft check, not a request for extra output, a read-only reply or a shorter note. Preserve opaque identifiers, paths, code, schema keys, required verbatim quotations and exact search or match strings byte for byte. Long legitimate words and technical atoms stay intact. This governs only the write already being made and authorizes no edits to other existing records."
export const READABLE_PROSE_REMINDER = "WORD BOUNDARY AUDIT for the next write: human-language values are prose, not compact identifiers. Put an ASCII space between every pair of prose words and before numbers and citations. Inspect uninterrupted letter runs longer than 20 characters and split fused prose, including copied old facts. Preserve real technical atoms and exact match strings. Make the requested complete write; do not output this audit."

export const GPT_FAMILIES = new Set(["gpt", "gpt-sol", "gpt-astra", "gpt-luna", "gpt-terra", "gpt-pro", "gpt-mini", "gpt-nano", "gpt-codex"])
export const GPT_MODEL_IDS = new Set([
  "gpt-6.2-sol", "gpt-6.2-sol-fast", "gpt-6.2-astra",
  "gpt-6.1-sol", "gpt-6.1-sol-fast", "gpt-6-astra", "gpt-6-sol", "gpt-6-luna",
])
const catalogFamilies = new Map()

// @beacon[
//   id=opc-prose@isGptModel,
//   slice_labels=opc-agents-prompts,
//   kind=ast,
//   comment=Decides OpenAI GPT model membership from hardcoded GPT_FAMILIES, live OpenCode catalog families populated at setup, and exact hardcoded GPT_MODEL_IDS fallback when the catalog is absent.,
// ]
/** Decide GPT membership from providerID plus typed model/catalog family (exact configured ids only when catalog is absent). @param {any} model */
export function isGptModel(model) {
  if (model?.providerID !== "openai") return false
  if (typeof model.family === "string" && model.family) return GPT_FAMILIES.has(model.family)
  const known = catalogFamilies.get(model.id) ?? catalogFamilies.get(model.modelID)
  if (typeof known === "string" && known) return GPT_FAMILIES.has(known)
  return GPT_MODEL_IDS.has(model.id) || GPT_MODEL_IDS.has(model.modelID)
}

/** Populate the OpenAI model -> family map from OpenCode's catalog. @param {any} response */
function loadCatalogFamilies(response) {
  const models = response && typeof response === "object" && "data" in response ? response.data : response
  if (!Array.isArray(models)) return
  catalogFamilies.clear()
  for (const item of models) {
    if (item?.providerID !== "openai" || typeof item.family !== "string" || !item.family) continue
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
//   comment=Loads OpenAI catalog model families at setup and adds the tested strong GPT spacing instruction, late user reminder, and medium verbosity on primary context requests matched by isGptModel; preserves original history and tool bytes response ownership and authority over other records.,
// ]
const ReadableProsePlugin = {
  id: "opencode-companion.readable-prose",
  async setup(ctx) {
    try {
      if (typeof ctx?.model?.list === "function") loadCatalogFamilies(await ctx.model.list())
    } catch { /* exact GPT_MODEL_IDS fallback remains active when catalog is unavailable */ }
    await ctx.session.hook("context", applyReadableProse, { providerID: "openai" })
    await ctx.session.hook("context", applyGptVerbosity, { providerID: "openai" })
  },
}

export default ReadableProsePlugin
