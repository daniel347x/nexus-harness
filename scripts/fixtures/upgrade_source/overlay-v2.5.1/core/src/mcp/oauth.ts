// ── excerpt · packages/core/src/mcp/oauth.ts lines 59–62 · upstream v2.5.1 d98c6c1 ──
    const fetch = yield* FetchHttpClient.Fetch
    // Bun's idle deadline is off because a tool call can stay silent for minutes; the MCP execution timeout still
    // applies. Requests use `FetchHttpClient.Fetch`, which an embedder can replace, rather than the global fetch.
    const send: FetchLike = (url, init) => fetch(url, { ...init, timeout: false } as BunFetchRequestInit)
// ── excerpt · packages/core/src/mcp/oauth.ts lines 105–105 · upstream v2.5.1 d98c6c1 ──
          const response = yield* Effect.tryPromise({ try: () => send(url, init), catch: (error) => error })
