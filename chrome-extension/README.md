# chrome-extension — our Chrome extension for OpenCode's web view

A small, unpacked Chrome extension that runs on the OpenCode web view
(`http://127.0.0.1:4096/*`, served by OpenCode's background service).

Why it exists: OpenCode has no plugin system for its web page, and the web
view shows MCP tool calls by name only (no arguments, no output). This
extension adds what we need, reading OpenCode's own HTTP API rather than
the page, so OpenCode upgrades don't break it.

Planned modules, in order:

1. **Tool-call panel** — every tool call in the current session with its full
   arguments and output, plus reasoning; live as new turns arrive.
2. **Transcription control widget** — ported from the TypingMind extension.
3. **Payload visuals** — the TypingMind payload extension's displays
   (functionality stays server-side, in `proxy/` and `plugins/`).

Install: chrome://extensions → Developer mode → Load unpacked → this folder.

Documentation lives in Workflowy (OpenCode EXTENSIONS, PLUGINS AND PROXIES Dock).
