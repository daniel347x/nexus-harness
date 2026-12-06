// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 26–26 · upstream v2.4.5 891bb1b ──
const resource = "https://api.openai.com/v1"
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 30–30 · upstream v2.4.5 891bb1b ──
const methodID = Integration.MethodID.make("chatgpt-token-sharing")
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 317–329 · upstream v2.4.5 891bb1b ──
      "model.request",
      (evt) =>
        Effect.gen(function* () {
          if (!chatgpt) return
          const session = yield* ctx.session
            .get({ sessionID: evt.sessionID })
            .pipe(Effect.orElseSucceed(() => undefined))
          // Mirror the Codex client's session headers: ChatGPT derives prompt-cache affinity from session-id.
          evt.headers["session-id"] = session ? SessionAffinity.get(session) : evt.sessionID
          evt.headers["thread-id"] = evt.sessionID
          evt.headers["x-client-request-id"] = evt.sessionID
        }),
      { providerID },
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 339–339 · upstream v2.4.5 891bb1b ──
          baseURL: resource,
