// ── excerpt · packages/core/src/mcp/index.ts lines 451–451 · upstream v2.5.1 d98c6c1 ──
      const fetch = yield* FetchHttpClient.Fetch
// ── excerpt · packages/core/src/mcp/index.ts lines 630–630 · upstream v2.5.1 d98c6c1 ──
                          Effect.provideService(FetchHttpClient.Fetch, fetch),
// ── excerpt · packages/core/src/mcp/index.ts lines 1419–1464 · upstream v2.5.1 d98c6c1 ──
        callTool: Effect.fn("MCP.callTool")(function* (input) {
          const server = ServerName.make(input.server)
          const call = (connection: McpClient.Connection) =>
            connection.callTool({ name: input.name, args: input.args, sessionID: input.sessionID })
          // A lost reply is final: the call had been sent and may have run, so it is not sent again.
          const failed = (owner: string) =>
            Effect.mapError((error: Error) =>
              error instanceof ToolCallError
                ? error
                : new ToolCallError({
                    server,
                    tool: input.name,
                    message:
                      error instanceof McpError.ReplyLostError
                        ? `MCP tool "${input.name}" on ${owner} "${server}" lost its reply before it finished. It may already have run, and OpenCode did not repeat it. Check before calling it again.`
                        : `MCP tool "${input.name}" on ${owner} "${server}" failed: ${error.message}`,
                  }),
            )
          // An attached client owns the tools it lists, even when a configured server shares its name, and
          // owns its name outright when no configured server has it.
          const client = attached.get(server)?.at(-1)
          if (client && (client.tools.some((tool) => tool.name === input.name) || !entries.has(server)))
            return yield* call(client.client).pipe(failed("client"))
          const target = yield* connected(server)
          if (!target.client)
            return yield* new ToolCallError({
              server,
              tool: input.name,
              message: McpLifecycle.unavailable(server, target.entry.phase),
            })
          // A call our own reconnect cut off had been sent and may have run, so it fails here instead of being sent again.
          const once = (connection: McpClient.Connection) =>
            call(connection).pipe(
              Effect.mapError((error) =>
                error instanceof McpError.RequestInterruptedError
                  ? new ToolCallError({
                      server,
                      tool: input.name,
                      message: `MCP tool "${input.name}" on server "${server}" was interrupted when the connection was replaced. It may already have run, and OpenCode did not repeat it. Check before calling it again.`,
                    })
                  : error,
              ),
            )
          return yield* target.entry.connection.recovering(target.client, once).pipe(failed("server"))
        }),
        instructions: Effect.fn("MCP.instructions")(function* () {
