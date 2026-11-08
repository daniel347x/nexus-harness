// ── excerpt · packages/core/src/mcp/index.ts lines 209–209 · upstream v2.2.6 dc2ffcf ──
      const fetch = yield* FetchHttpClient.Fetch
// ── excerpt · packages/core/src/mcp/index.ts lines 273–273 · upstream v2.2.6 dc2ffcf ──
                    Effect.provideService(FetchHttpClient.Fetch, fetch),
// ── excerpt · packages/core/src/mcp/index.ts lines 810–837 · upstream v2.2.6 dc2ffcf ──
        callTool: Effect.fn("MCP.callTool")(function* (input) {
          const server = ServerName.make(input.server)
          const call = (connection: McpClient.Connection) =>
            connection.callTool({ name: input.name, args: input.args, sessionID: input.sessionID })
          const failed = (owner: string) =>
            Effect.mapError(
              (error: Error) =>
                new ToolCallError({
                  server,
                  tool: input.name,
                  message: `MCP tool "${input.name}" on ${owner} "${server}" failed: ${error.message}`,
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
              message: unavailable(server, target.entry.status),
            })
          return yield* target.entry.connection.recovering(target.client, call).pipe(failed("server"))
        }),
        instructions: Effect.fn("MCP.instructions")(function* () {
