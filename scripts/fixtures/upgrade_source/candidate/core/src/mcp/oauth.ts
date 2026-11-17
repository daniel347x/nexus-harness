// ── excerpt · packages/core/src/mcp/oauth.ts lines 47–51 · upstream v2.2.6 dc2ffcf ──
  const fetch = yield* FetchHttpClient.Fetch
  const base: FetchLike = (url, init) => fetch(url, { ...init, timeout: false } as BunFetchRequestInit)
  const send: FetchLike = (url, init) => {
    const key = refreshKey(url, init)
    if (key === undefined) return base(url, init)
// ── excerpt · packages/core/src/mcp/oauth.ts lines 74–74 · upstream v2.2.6 dc2ffcf ──
          const response = yield* Effect.tryPromise({ try: () => send(url, init), catch: (error) => error })
