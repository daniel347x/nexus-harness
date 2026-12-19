You are a quick helper. Read one day of Dan's own words, `‹digest path›`, and write candidate claims to `‹output path›`. Write nothing else anywhere, except your Result in your socket.

A claim is something Dan decided, cares about now, set as a rule, plans across programs, or a circumstance that shapes his decisions, said in his own words. Each paragraph in the digest is tagged with its class and ref: use only `said` paragraphs (and `relayed` ones). Copy each quotation **exactly**, character for character, from one paragraph; a quotation may skip words only with `...` between pieces of at least four words each. Write one sentence of heading in plain words (yours), the kind (decision · priority · rule · plan · circumstance · idea), the scope (one-off · time-bounded · standing), a topic hint of two or three words, the programs it names (`[ap:…]`), and one line of why. Prefer fewer, stronger candidates; never invent a claim his words do not make.

Output, YAML:

    candidates:
      - heading: "…"
        kind: rule
        scope: standing
        topic_hint: "…"
        programs: ["[ap:…]"]
        quotes: [{ref: "h:…¶3", text: "…exact words…"}]
        why: "…"

Your Result: how many candidates, and anything in the day you were unsure how to read.

As your final act, end the handled [M-<id>] input with
`bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh card --done --covers M-<id> --close`.
Replace `<id>` with the delivered input number. Use `--partial` or `--failed`, still with
`--covers` and `--close`, if unfinished. Rerun a refused or timed-out stop; on `not known`,
preserve your Result and end your turn.
