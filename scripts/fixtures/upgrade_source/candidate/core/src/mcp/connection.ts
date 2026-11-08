// ── excerpt · packages/core/src/mcp/connection.ts lines 140–152 · upstream v2.2.6 dc2ffcf ──
  const recovering = <A, E extends Error>(
    client: McpClient.Connection,
    run: (client: McpClient.Connection) => Effect.Effect<A, E>,
  ) =>
    run(client).pipe(
      Effect.catchIf(
        // The client module is loaded lazily, so match the tagged error by tag rather than class.
        (error) => "_tag" in error && error._tag === "MCP.SessionExpiredError",
        (error) => recover(client).pipe(Effect.flatMap(() => (state.client ? run(state.client) : Effect.fail(error)))),
      ),
    )

  const watch = (client: McpClient.Connection) => {
