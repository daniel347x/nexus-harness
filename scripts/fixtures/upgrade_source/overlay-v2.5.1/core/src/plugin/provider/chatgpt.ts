// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 27–27 · upstream v2.5.1 d98c6c1 ──
const resource = "https://api.openai.com/v1"
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 31–31 · upstream v2.5.1 d98c6c1 ──
const methodID = Integration.MethodID.make("chatgpt-token-sharing")
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 290–302 · upstream v2.5.1 d98c6c1 ──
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
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 312–312 · upstream v2.5.1 d98c6c1 ──
          baseURL: resource,
