// Verbatim v2.0.24 excerpts, e7a34f09; unrelated declarations elided.
      const recovering = <A, E extends Error>(
        name: ServerName,
        entry: ServerEntry,
        connection: McpClient.Connection,
        run: (connection: McpClient.Connection) => Effect.Effect<A, E>,
      ) =>
        run(connection).pipe(
          Effect.catchIf(
            // The client module is loaded lazily, so match the tagged error by tag rather than class.
            (error) => "_tag" in error && error._tag === "MCP.SessionExpiredError",
            (error) =>
              recover(name, entry, connection).pipe(
                Effect.flatMap(() => (entry.client ? run(entry.client) : Effect.fail(error))),
              ),
          ),
        )

      const loadCatalog = (name: ServerName, entry: ServerEntry, connection: McpClient.Connection) =>

        callTool: Effect.fn("MCP.callTool")(function* (input) {
          const target = yield* requireServer(input.server)
          yield* target.entry.startup.await
          if (!target.entry.client)
            return yield* new ToolCallError({
              server: target.name,
              tool: input.name,
              message: unavailable(target.name, target.entry.status),
            })
          const result = yield* recovering(target.name, target.entry, target.entry.client, (connection) =>
            connection.callTool({ name: input.name, args: input.args, sessionID: input.sessionID }),
          ).pipe(
            Effect.mapError(
              (error) =>
                new ToolCallError({
                  server: target.name,
                  tool: input.name,
                  message: `MCP tool "${input.name}" on server "${target.name}" failed: ${error.message}`,
                }),
            ),
          )
          return { ...result, server: target.name, tool: input.name }
        }),
        instructions: Effect.fn("MCP.instructions")(function* () {
