// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 28–28 · upstream v2.6.6 bd15a6c ──
const resource = "https://api.openai.com/v1"
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 32–32 · upstream v2.6.6 bd15a6c ──
const methodID = Integration.MethodID.make("chatgpt-token-sharing")
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 293–305 · upstream v2.6.6 bd15a6c ──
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
// ── excerpt · packages/core/src/plugin/provider/chatgpt.ts lines 315–315 · upstream v2.6.6 bd15a6c ──
          baseURL: resource,
