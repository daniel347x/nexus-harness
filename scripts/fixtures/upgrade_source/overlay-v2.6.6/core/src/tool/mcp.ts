// ── excerpt · packages/core/src/tool/mcp.ts lines 83–187 · upstream v2.6.6 bd15a6c ──
          yield* tools.transform((editor) => {
            for (const tool of discovered) {
              // MCP Apps: a tool the server shows only to its app is never offered to the model.
              if (apps && !appView(tool).visibility.includes("model")) continue
              const view = apps ? appView(tool).resourceUri : undefined
              editor.add({
                name: tool.name,
                options: {
                  namespace: namespace(tool.server),
                  // MCP only defines idempotentHint for tools that write; a read-only tool is safe to repeat too.
                  codemode:
                    tool.codemode === false
                      ? false
                      : tool.annotations?.readOnlyHint === true || tool.annotations?.idempotentHint === true
                        ? { idempotent: true }
                        : true,
                },
                description: tool.description ?? "",
                input: tool.inputSchema as JsonSchema.JsonSchema,
                output: (tool.outputSchema ?? {}) as JsonSchema.JsonSchema,
                execute: (input, context) =>
                  Effect.gen(function* () {
                    yield* permission.assert({
                      action: name(tool.server, tool.name),
                      resources: ["*"],
                      save: ["*"],
                      metadata: { input: input ?? {} },
                      ...Permission.invocation(context),
                    })
                    const result = yield* mcp
                      .callTool({
                        server: tool.server,
                        name: tool.name,
                        args: (input ?? {}) as Record<string, unknown>,
                        sessionID: context.sessionID,
                      })
                      .pipe(
                        Effect.catchTags({
                          "MCP.NotFoundError": (error) =>
                            new ToolFailure({ message: `MCP server "${error.server}" is not available` }),
                          "MCP.ToolCallError": (error) => new ToolFailure({ message: error.message }),
                        }),
                      )
                    if (result.isError) {
                      const text = result.content
                        .flatMap((part) => (part.type === "text" ? [part.text] : []))
                        .join("\n")
                        .trim()
                      const message =
                        result.structured != null && (context.codemode || !text)
                          ? JSON.stringify(result.structured)
                          : text || "MCP tool returned an error"
                      return yield* new ToolFailure({ message })
                    }
                    const content = yield* Effect.forEach(result.content, (part) => toContent(part, toolOutput))
                    const text = content.flatMap((part) => (part.type === "text" ? [part.text] : [])).join("\n")
                    const output = () => {
                      if (result.structured !== undefined) return result.structured
                      if (text === "") return null
                      // Agents assume JSON returned as text is already an object, so parse it when the server declares no schema.
                      if (tool.outputSchema === undefined && (text.startsWith("{") || text.startsWith("[")))
                        return Option.getOrElse(decodeJson(text), () => text)
                      return text
                    }
                    return {
                      output: output(),
                      ...(content.length === 0 ? {} : { content }),
                      // The app reads its view and calls the server back by these; the model never sees metadata.
                      ...(view
                        ? {
                            metadata: {
                              mcpApp: {
                                server: tool.server,
                                resourceUri: view,
                                // Text, links and text resources only: binary data is already kept once for the model, and the
                                // view can fetch it through the server.
                                content: result.blocks.filter(
                                  (block) =>
                                    block.type === "text" ||
                                    block.type === "resource_link" ||
                                    (block.type === "resource" && isRecord(block.resource) && "text" in block.resource),
                                ),
                                ...(result.structured === undefined ? {} : { structuredContent: result.structured }),
                                ...(result.meta ? { meta: result.meta } : {}),
                              },
                            },
                          }
                        : {}),
                    }
                  }).pipe(
                    Effect.mapError((error) => {
                      if (error instanceof ToolFailure) return error
                      if (error instanceof Permission.BlockedError)
                        return new ToolFailure({ message: error.message, error })
                      if (error instanceof Permission.CorrectedError)
                        return new ToolFailure({ message: error.feedback, error })
                      return new ToolFailure({ message: `Unable to execute ${name(tool.server, tool.name)}`, error })
                    }),
                  ),
              })
            }
          })
        }),
      )
      .pipe(Effect.forkScoped)
