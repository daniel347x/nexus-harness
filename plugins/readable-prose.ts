/** Writer-side request controls only: no HTTP hook, response reader, formatter or gate. */
export const READABLE_PROSE_RULE = "Dan reads the actual technical notes. Write normal readable prose with ordinary spaces in every emitted natural-language value, including tool arguments, technical status, evidence, handoffs and YAML or JSON strings. Put a space between words and before numbers, commit references and citations. Be brief by choosing fewer words, never by removing spaces. When carrying old facts forward, restate them with normal spacing instead of copying fused words. A full replacement note is new output: its prose must be readable too, even where the facts are unchanged. Before sending a prose write, inspect the draft and separate any joined words or word-number or word-citation joins. Preserve opaque identifiers, paths, code, schema keys, required verbatim quotations and exact search or match strings byte for byte. This governs the write already being made; it does not authorize edits to other existing records."

/** @param {any} event */
export function applyReadableProse(event) {
  if (event.model?.providerID !== "openai" || !event.model?.id?.startsWith("gpt-")) return
  if (!Array.isArray(event.system)) return
  if (event.system.some(part => part?.type === "text" && part.text === READABLE_PROSE_RULE)) return
  // Replace the list, not a cached baseline part or any conversation/tool content.
  event.system = [...event.system, { type: "text", text: READABLE_PROSE_RULE }]
}

/** Set GPT primary prose verbosity without mutating the shared option baseline. @param {any} event */
export function applyGptVerbosity(event) {
  if (event.model?.providerID !== "openai" || !event.model?.id?.startsWith("gpt-")) return
  if (event.options?.textVerbosity === "medium") return
  event.options = { ...event.options, textVerbosity: "medium" }
}

// @beacon[
//   id=opc-prose@ReadableProsePlugin,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Adds one idempotent GPT prose instruction and selects medium text verbosity on each primary context request; preserves history/tool bytes and response ownership and authorizes no other record edits.,
// ]
const ReadableProsePlugin = {
  id: "opencode-companion.readable-prose",
  async setup(ctx) {
    await ctx.session.hook("context", applyReadableProse, { providerID: "openai" })
    await ctx.session.hook("context", applyGptVerbosity, { providerID: "openai" })
  },
}

export default ReadableProsePlugin
