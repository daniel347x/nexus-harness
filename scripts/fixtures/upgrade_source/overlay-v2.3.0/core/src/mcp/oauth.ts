// ── excerpt · packages/core/src/mcp/oauth.ts lines 57–60 · upstream v2.3.0 a6b15d3 ──
    const fetch = yield* FetchHttpClient.Fetch
    // Bun's idle deadline is off because a tool call can stay silent for minutes; the MCP execution timeout still
    // applies. Requests use `FetchHttpClient.Fetch`, which an embedder can replace, rather than the global fetch.
    const send: FetchLike = (url, init) => fetch(url, { ...init, timeout: false } as BunFetchRequestInit)
// ── excerpt · packages/core/src/mcp/oauth.ts lines 68–68 · upstream v2.3.0 a6b15d3 ──
          const response = yield* Effect.tryPromise({ try: () => send(url, init), catch: (error) => error })
