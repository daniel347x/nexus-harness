/** Writer-side request controls only: no HTTP hook, response reader, formatter or gate. */
export const READABLE_PROSE_RULE = "Dan reads the actual technical notes. WORD SPACING IS REQUIRED in every emitted natural-language value, including tool arguments, titles, technical status, evidence, handoffs and YAML or JSON strings. Write one word at a time with an ordinary ASCII space between adjacent words. Never concatenate two prose words, a word and a number, or a word and a citation. Prose is not an identifier: status and handoff values must be complete normally spaced phrases. Shorten by choosing fewer words, never by removing spaces. When carrying old facts forward, restate them with normal spacing; a full replacement note is all new output, even where its facts are unchanged. Defective examples: `Checkedthecurrentbranchandpushedthefix`, `Therearenoremainingcontractitems`, `at20:51` and `commit2b2b633`. Correct forms: \"Checked the current branch and pushed the fix\", \"There are no remaining contract items\", \"at 20:51\" and \"commit 2b2b633\". Before sending each prose write, perform a WORD BOUNDARY AUDIT: scan every line and every quoted human-language scalar; inspect each uninterrupted letter run longer than 20 characters and each word-number or word-citation boundary; split any fused prose into its intended words. This is a draft check, not a request for extra output, a read-only reply or a shorter note. Preserve opaque identifiers, paths, code, schema keys, required verbatim quotations and exact search or match strings byte for byte. Long legitimate words and technical atoms stay intact. This governs only the write already being made and authorizes no edits to other existing records."
export const READABLE_PROSE_REMINDER = "WORD BOUNDARY AUDIT for the next write: human-language values are prose, not compact identifiers. Put an ASCII space between every pair of prose words and before numbers and citations. Inspect uninterrupted letter runs longer than 20 characters and split fused prose, including copied old facts. Preserve real technical atoms and exact match strings. Make the requested complete write; do not output this audit."

// @beacon[
//   id=opc-prose@applyReadableProse,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Adds the tested strong GPT spacing rule and an idempotent late user reminder before the latest user turn; copies prepared arrays without changing original message content tools options or persisted history.,
// ]
/** Add draft spacing checks and the late reminder to a prepared GPT request. @param {any} event */
export function applyReadableProse(event) {
  if (event.model?.providerID !== "openai" || !event.model?.id?.startsWith("gpt-")) return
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
  if (event.model?.providerID !== "openai" || !event.model?.id?.startsWith("gpt-")) return
  if (event.options?.textVerbosity === "medium") return
  event.options = { ...event.options, textVerbosity: "medium" }
}

// @beacon[
//   id=opc-prose@ReadableProsePlugin,
//   slice_labels=opc-basic,
//   kind=ast,
//   comment=Adds the tested strong GPT spacing instruction and late user reminder and selects medium verbosity on primary context requests; preserves original history and tool bytes response ownership and authority over other records.,
// ]
const ReadableProsePlugin = {
  id: "opencode-companion.readable-prose",
  async setup(ctx) {
    await ctx.session.hook("context", applyReadableProse, { providerID: "openai" })
    await ctx.session.hook("context", applyGptVerbosity, { providerID: "openai" })
  },
}

export default ReadableProsePlugin
