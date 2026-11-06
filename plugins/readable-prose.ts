/** Writer-side instruction only: no HTTP hook, response reader, formatter or gate. */
export const READABLE_PROSE_RULE = "Dan reads the technical record itself, not only its human summary. Write every newly authored natural-language value as readable prose with ordinary word spacing, including tool arguments, YAML/JSON string values, status, evidence, handoff and next-step fields. These values are prose, not compact code. When restating facts from glued records, rewrite the wording into normally spaced phrases rather than copying their compressed spelling. Keep a separating space before numbers, commit references and citations in prose (for example, 'at 20:51:35' and 'commit 2b2b633'). Shorten by selecting fewer words, never by joining words or labels. Before emitting a prose write, check the draft for fused words and word/number/citation joins and correct that draft. Preserve opaque identifiers, paths, code, schema keys and required verbatim quotations exactly; search/match strings must remain byte-exact even when the source has bad spacing. This is a rule for new writing, not an instruction to repair existing records."

/** @param {any} event */
export function applyReadableProse(event) {
  if (event.model?.providerID !== "openai" || !event.model?.id?.startsWith("gpt-")) return
  if (!Array.isArray(event.system)) return
  if (event.system.some(part => part?.type === "text" && part.text === READABLE_PROSE_RULE)) return
  // Replace the list, not a cached baseline part or any conversation/tool content.
  event.system = [...event.system, { type: "text", text: READABLE_PROSE_RULE }]
}

// @beacon[
//   id=opc-prose@ReadableProsePlugin,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Adds one idempotent readable-prose instruction to GPT primary requests through the public context hook; leaves history/tool bytes/options and response ownership untouched and never repairs existing records.,
// ]
const ReadableProsePlugin = {
  id: "opencode-companion.readable-prose",
  async setup(ctx) {
    await ctx.session.hook("context", applyReadableProse, { providerID: "openai" })
  },
}

export default ReadableProsePlugin
