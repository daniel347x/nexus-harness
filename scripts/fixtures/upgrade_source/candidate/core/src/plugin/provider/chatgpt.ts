// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 26–26 · upstream v2.2.6 dc2ffcf ──
const resource = "https://api.openai.com/v1"
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 30–30 · upstream v2.2.6 dc2ffcf ──
const methodID = Integration.MethodID.make("chatgpt-token-sharing")
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 277–277 · upstream v2.2.6 dc2ffcf ──
          // Mirror the Codex client's session headers: ChatGPT derives prompt-cache affinity from session-id.
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 292–292 · upstream v2.2.6 dc2ffcf ──
          baseURL: resource,
