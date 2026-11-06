# `read-aloud-doc` — stripped structural fixtures of the five real View documents

Regression inputs for A4's document sectioner (`static/read-aloud-doc.js`): the Markdown structure and
long-list distributions of the five documents measured in design [ap:NGKKL7] §9, with every private word
replaced by generic filler.

**Recorded, not hand-written approximations. Do not edit them to make a test pass.** They are recipes,
not documents: 126 KB of JSON (121 KB of line recipe) reconstructs 1,709,775 characters of structurally
identical Markdown.

| fixture | source | View render | current chars | lines | headings | recipe chars | §9 chars | §9 headings | §9 sections |
|---|---|---|---|---|---|---|---|---|---|
| `master-spec.json` | MasterSpec subtree [ap:6CQWSR] | `glimpse.run` raw subtree dump | 561,147 | 3,923 | 790 | 50,206 | 561,147 | 790 | 14 |
| `manager-sessions-instructions.json` | slice group "Manager Sessions Instructions" (`grp-1beea0e4…`, root `adee3c89…`) | `glimpse.run` persisted slice-group render | 868,764 | 4,230 | 413 | 55,821 | 825,673 | 392 | 21 |
| `manager-app-dock.json` | Manager App Dock [ap:3FAH7A] | `anchor.dock.render` (stop at child Docks) | 206,696 | 347 | 22 | 7,192 | 202,544 | 22 | 6 |
| `categorization.json` | Categorization [ap:ELPW98] | `glimpse.run` raw subtree dump | 50,665 | 435 | 22 | 6,384 | 47,745 | 22 | 3 |
| `skyview.json` | SkyView [ap:X28CJU] | `glimpse.run` raw subtree dump | 22,503 | 97 | 17 | 1,480 | 23,289 | 19 | 2 |

Current numbers are the 2026-11-06 renders; the §9 columns are the design's 2026-11-05 measurements. Only
the MasterSpec matches the §9 totals exactly (561,147 characters, 790 headings). The other four moved
(the slice group, Dock and Categorization grew; SkyView shrank and lost two headings), though their
section counts under the study prototype's constants are unchanged. **The current renders are not claimed
to equal the §9 numbers.**

`manager-app-dock.json` carries the long-list regression: a **contiguous top-level list block of 80,317
characters in 54 lines (26 top-level items), starting at line 83**, with no blank line inside it. In
Workflowy's render this is *one* list unit — the shape that §9 says must never become one 77K-character
section. The fixture keeps its item boundaries, prefixes and line lengths exactly.

## What is preserved, and what is not

Preserved exactly (verified against the raw render, see below):

- **line lengths** (Unicode code points; the reconstruction is BMP-only so JS `String.length` agrees)
  and the total document length;
- **line kinds and block prefixes**: ATX heading level and hashes, top-level and nested list markers
  (bullet, ordered, indent depth), list continuation indent, blockquote markers, leading indentation;
- **blank-line positions**, including whitespace-only lines;
- **fenced code blocks**: every opening line (language info string included) and closing line verbatim,
  and the exact line structure inside the fence;
- **horizontal rules and table separator lines verbatim**; table rows keep every cell boundary (`|`) at
  the same character offset with the same cell lengths;
- **sentence and word boundaries**: per line, the number of words, how many words each sentence has, and
  each sentence's trailing punctuation run (`.`, `?`, `!`, `…` plus closing quotes/brackets, or nothing).

Not preserved: prose (all words are filler), heading text (generic numbered headings), inline emphasis,
links, inline code, emoji, `#tags` and AP-IDs, punctuation inside a sentence other than its trailing run,
internal runs of multiple spaces (collapsed to one; the line length is redistributed over its words),
code-block contents and table cell contents. Filler words are drawn from a fixed lorem-ipsum vocabulary
(`lorem`, `ipsum`, …) by position and length, never from the source.

A critical check: reconstructed fixtures produce **the same `units()` list and the same section cuts as
the raw renders** under the study prototype (`read-aloud-study/measure.py`, `DOC_ONE` 15,000,
target floor 12,000, section max 48,000) — same unit count, same kinds, same start offsets and lengths.
A4's final constants are higher (`DOC_ONE` 24,000, floor 16,000, target ceiling 40,000). The study also
multiplied section costs by 4, which the written design does not. With the final constants but that old
multiplier the prototype gives **14 / 21 / 6 / 3 / 1** sections. The shipped sectioner follows the written
formula (no ×4) and gives **14 / 22 / 6 / 2 / 1** on these current fixtures. Those counts are tested in
`read-aloud-doc.test.cjs`, alongside an independent exhaustive oracle for the written costs; they are not
an attempt to reproduce §9's old-constant measurements.

## Format `opc-read-aloud-doc-fixture/1`

Metadata blocks (`format`, `doc`, `name`, `source`, `historical`, `observed`) are for provenance and
reading; a decoder only needs `prefixes`, `lines`, `trailing_newline`. `source.sha256` is the SHA-256 of
the raw UTF-8 render the recipe was made from; `historical` is §9; `observed` holds the render's
structural statistics and `recipe_chars`.

- `prefixes`: string table of structural leading text shared by lines (`""`, `"- "`, `"  - "`, `"### "`,
  `"> "`, `"  12. "`, …). Lines refer to it by index.
- `trailing_newline`: whether the source render ended with `\n`.
- `lines`: one record per line, in order.

Line records (a bare `0`, else an array whose first element is the type):

| record | meaning | reconstruction |
|---|---|---|
| `0` | empty line | `""` |
| `[1, p, n, spec]` | text line (paragraph, list item body, blockquote body, code interior) | `prefixes[p]` + body of exactly `n` chars from `spec` |
| `[2, p, [c1, c2, …]]` | table data row | `prefixes[p]` + `"\|" + cell₁ + "\|" + … + "\|"`, each cell `cᵢ` lowercase filler letters |
| `3, src` | horizontal rule | `src` verbatim |
| `4, src` | fenced-code delimiter line (opening or closing) | `src` verbatim |
| `5, src` | table separator row | `src` verbatim |
| `6, p, n` | ATX heading, numbered in document order | `prefixes[p]` + `Heading <k>` padded with filler words to exactly `n` chars (`H<k>` if that is already longer) |
| `7, src` | whitespace-only line | `src` verbatim |

**Segment spec** (the `spec` of a text line): the line body is cut after every run matching
`[.!?…]+[)"'\]]*(?=\s|$)`. For each resulting segment, in order, the spec concatenates its **decimal
word count** and its **trailing punctuation run** (empty for the last segment when the line does not end
in punctuation). `"12.7?9"` = three segments: 12 words ending `.`, 7 words ending `?`, 9 words with no
trailing punctuation. Word counts sum to the line's word count. Example: `[1, 3, 55, "12.7?9"]` is
`prefixes[3]` followed by a 55-character body of 28 words in that sentence shape.

**Body reconstruction**, exactly:

1. Parse the segments. `wc` = total word count, `punct` = total trailing-punctuation characters,
   `tokens` = word count plus one per zero-word segment that has a punctuation run.
2. The remaining characters are `letters = n − punct − (tokens − 1)`, distributed as evenly as possible:
   the first `letters mod wc` words get one character more than the rest.
3. Every word is `filler_word(length, index)`; the last word of each segment gets that segment's trailing
   punctuation appended. A zero-word segment contributes its punctuation run as its own token.
4. Tokens are joined with single spaces.

`filler_word(n, i)` repeats `WORD[i mod len(WORD)]` and slices to `n`; the vocabulary is the Python list
in `generate.py` and the JS array in `reconstruct.cjs`, kept identical. Table cells use
`filler_letters(n, i)` — `n` lowercase letters cycling from `"abcdefghijklmnopqrstuvwxyz"`. Heading
padding uses `filler_word` the same way.

### Reconstructing in a test

```js
const { load, loadText, reconstruct } = require('./fixtures/read-aloud-doc/reconstruct.cjs');

const text = loadText('manager-app-dock');          // the reconstructed Markdown string
const recipe = load('manager-app-dock');            // metadata + prefixes + lines
const again = reconstruct(recipe);                  // same string
```

```python
import json, generate           # generate.py in this folder is the reference decoder
recipe = json.load(open('manager-app-dock.json', encoding='utf-8'))
text = generate.decode(recipe)
```

`reconstruct.cjs` and `generate.py` decode byte-identically (the Python and Node reconstructions have the
same SHA-256 for all five documents).

## Re-capturing (only if a source document legitimately changes)

The raw renders are scratch and are not committed. Render each source to a UTF-8 file with the call in
the table (`output_file` on a Windows-accessible path), name them as `generate.py` expects, then:

```sh
python3 generate.py --raw <render-dir> --out . --check   # verify, write nothing
python3 generate.py --raw <render-dir> --out .
```

`--check` fails if any recipe's reconstruction differs from the render in length or in line structure.
After regenerating, update the source `sha256`, chars/lines and `observed` blocks (the script writes
them), and update the table above with both the new numbers and the unchanged §9 history.
