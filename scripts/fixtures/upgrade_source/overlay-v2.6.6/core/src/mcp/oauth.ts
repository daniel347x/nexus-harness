// ── excerpt · packages/core/src/mcp/oauth.ts lines 66–66 · upstream v2.6.6 bd15a6c ──
    const fetch = yield* FetchHttpClient.Fetch
// ── excerpt · packages/core/src/mcp/oauth.ts lines 72–78 · upstream v2.6.6 bd15a6c ──
    const send: FetchLike = (url, init) => {
      if (!configured || (url instanceof URL ? url : URL.parse(url))?.origin !== target?.url.origin)
        return fetch(url, { ...init, timeout: false } as BunFetchRequestInit)
      const headers = new Headers(configured)
      new Headers(init?.headers).forEach((value, key) => headers.set(key, value))
      return fetch(url, { ...init, headers, timeout: false } as BunFetchRequestInit)
    }
// ── excerpt · packages/core/src/mcp/oauth.ts lines 121–121 · upstream v2.6.6 bd15a6c ──
          const response = yield* Effect.tryPromise({ try: () => send(url, init), catch: (error) => error })
