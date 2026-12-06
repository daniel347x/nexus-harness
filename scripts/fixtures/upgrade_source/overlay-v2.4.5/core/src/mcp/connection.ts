// ── excerpt · packages/core/src/mcp/connection.ts lines 229–254 · upstream v2.4.5 891bb1b ──
  const recovering = <A, E extends Error>(
    client: McpClient.Connection,
    run: (client: McpClient.Connection) => Effect.Effect<A, E>,
  ) => {
    // A retry after reconnecting runs on the new client, so a refusal there must end that one.
    const attempt = (target: McpClient.Connection) =>
      run(target).pipe(
        Effect.tapError((error) =>
          error instanceof McpError.NeedsAuthError ? refused(target, error.message) : Effect.void,
        ),
      )
    return attempt(client).pipe(
      Effect.catchIf(
        (error) => error instanceof McpError.SessionExpiredError || error instanceof McpError.RequestInterruptedError,
        (error) =>
          recover(client).pipe(
            Effect.flatMap(() => {
              const replacement = current()?.client
              return replacement ? attempt(replacement) : Effect.fail(error)
            }),
          ),
      ),
    )
  }

  const watch = (client: McpClient.Connection) => {
