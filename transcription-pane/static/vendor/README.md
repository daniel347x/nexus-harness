# Local Markdown dependencies

Unmodified npm release assets; no build step or runtime CDN. Licenses beside them.

| Asset | Version / upstream | SHA-256 |
|---|---|---|
| `marked.umd.js` | marked 18.1.1, https://registry.npmjs.org/marked/-/marked-18.1.1.tgz | `b82b9334406d8bdd16b6236c08de1cb65b2a859873ca9503d9cc0b292ca3c12a` |
| `purify.min.js` | DOMPurify 3.4.17, https://registry.npmjs.org/dompurify/-/dompurify-3.4.17.tgz | `cd37898f9782adf54820c413191b5691803f0f137c799d6edcfd38523b4c2c31` |

`message-markdown.js` owns the display policy. HTML is escaped by the parser and
the result is sanitized with a small tag/attribute allow-list. Images are text,
not remote loads. Updates must retain those guarantees and rerun the Markdown
browser fixture (including malicious HTML/links) and all retained pane suites.
