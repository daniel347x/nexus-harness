// ── excerpt · packages/core/src/mcp/client.ts lines 92–106 · upstream v2.5.1 d98c6c1 ──
const describe = (error: unknown) => {
  if (!(error instanceof Error)) return String(error)
  const detail =
    error instanceof SdkHttpError
      ? `HTTP ${error.status}`
      : !(error instanceof SdkError) && "code" in error && typeof error.code === "string"
        ? error.code
        : undefined
  return detail && !error.message.includes(detail) ? `${error.message} (${detail})` : error.message
}

// Overloaded or restarting servers and dropped connections usually recover within a second.
// Fetch reports network failures as a TypeError carrying a system error code.
// 501 means the server will never support the request.
const isTransient = (error: unknown) =>
// ── excerpt · packages/core/src/mcp/client.ts lines 600–601 · upstream v2.5.1 d98c6c1 ──
    const { McpOAuth } = yield* Effect.promise(() => import("./oauth.js"))
    const fetch = yield* McpOAuth.loggedFetch({ server, directory: options.directory })
// ── excerpt · packages/core/src/mcp/client.ts lines 971–1011 · upstream v2.5.1 d98c6c1 ──
      callTool: (input) => {
        const call = Effect.tryPromise({
          try: (signal) =>
            client.callTool(
              {
                name: input.name,
                arguments: input.args ?? {},
                ...(input.sessionID === undefined ? {} : { _meta: { "ai.opencode/sessionID": input.sessionID } }),
              },
              {
                signal: claim(signal, input),
                timeout: execution,
                // Only asks for a progress token: progress on the response stream can keep proxies from closing it.
                // The SDK timeout does not reset on progress; execution is the hard wall.
                onprogress: () => {},
                // Always passed, even for a tool we haven't listed, so the SDK never falls back to listing
                // and caching the raw tools itself. Its types are narrower than what it reads (JSON values,
                // a string `$schema`); ours keep the server's values. Leaving out `outputSchema` skips the
                // SDK's output check: servers return results that miss or break their own schema (Zoom
                // answers a 204 with nothing), and failing the call would report a completed action as failed.
                toolDefinition: {
                  ...(listed.get(input.name) ?? { name: input.name, inputSchema: { type: "object" } }),
                  outputSchema: undefined,
                } as CallToolRequestOptions["toolDefinition"],
              },
            ),
          catch: (error) => error,
        })
        // A modern server rejects headers mirrored from a stale definition before running the tool,
        // so relist and retry once with the fresh definition.
        return call.pipe(
          Effect.catchIf(
            (error) => connection.modern && error instanceof ProtocolError && error.code === HEADER_MISMATCH,
            () => connection.tools().pipe(Effect.andThen(call)),
          ),
          Effect.mapError(failure),
          Effect.tapError((error) => Effect.logWarning("failed to call MCP tool", { server, error: error.message })),
          Effect.map(toCallToolResult),
        )
      },
      onClose: (callback) => {
