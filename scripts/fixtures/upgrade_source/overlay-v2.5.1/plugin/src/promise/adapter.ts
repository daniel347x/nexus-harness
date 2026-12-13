// ── excerpt · packages/plugin/src/promise/adapter.ts lines 47–79 · upstream v2.5.1 d98c6c1 ──
const makeStreams = Effect.fn("Plugin.Event.makeStreams")(function* () {
  const context = yield* Effect.context<Scope.Scope>()
  const subscriptions = new Set<() => Promise<IteratorResult<unknown>>>()
  // Async iterators own separate scopes, so close them when the plugin unloads.
  yield* Effect.addFinalizer(() => Effect.promise(() => Promise.all(Array.from(subscriptions, (close) => close()))))

  return (<A, E>(stream: Stream.Stream<A, E>, options?: { readonly signal?: AbortSignal }): AsyncIterable<A> => ({
    [Symbol.asyncIterator]() {
      const iterator = Stream.toAsyncIterableWith(stream, context)[Symbol.asyncIterator]()
      const close = () => {
        subscriptions.delete(close)
        options?.signal?.removeEventListener("abort", abort)
        return iterator.return?.() ?? Promise.resolve({ done: true as const, value: undefined })
      }
      const abort = () => {
        void close()
      }
      subscriptions.add(close)
      options?.signal?.addEventListener("abort", abort, { once: true })
      if (options?.signal?.aborted) abort()
      return {
        next: () =>
          iterator.next().then(
            (result) => (result.done ? close().then(() => result) : result),
            (error: unknown) => close().then(() => Promise.reject(error)),
          ),
        return: close,
      }
    },
  })) satisfies StreamAdapter
})

const rpcFromEffect = Effect.fn("Plugin.Rpc.fromEffect")(function* (host: HostRpc, streams: StreamAdapter) {
// ── excerpt · packages/plugin/src/promise/adapter.ts lines 226–226 · upstream v2.5.1 d98c6c1 ──
        const encodeOpenCodeEvent = Schema.encodeUnknownEffect(OpenCodeEvent)
// ── excerpt · packages/plugin/src/promise/adapter.ts lines 371–385 · upstream v2.5.1 d98c6c1 ──
          event: {
            subscribe: <
              Type extends Exclude<OpenCodeEvent["type"], "server.connected" | `experimental.space.${string}`>,
            >(
              options?: SubscribeOptions<Type>,
            ) =>
              streams(
                host.event.subscribe({ types: options?.types }).pipe(
                  Stream.mapEffect((event) => encodeOpenCodeEvent(event)),
                  Stream.map((event) => event as SelectedEvent<OpenCodeEvent, Type>),
                ),
                options,
              ),
          },
          experimental: {
// ── excerpt · packages/plugin/src/promise/adapter.ts lines 589–622 · upstream v2.5.1 d98c6c1 ──
                host.tool.transform((editor) =>
                  callback({
                    list: () => editor.list().map((tool) => ({ ...tool, execute: promiseExecutor(tool.execute) })),
                    get: (id) => {
                      const tool = editor.get(id)
                      return tool ? { ...tool, execute: promiseExecutor(tool.execute) } : undefined
                    },
                    namespace: editor.namespace,
                    add: (tool: Info) =>
                      editor.add({
                        ...tool,
                        execute: (input, context) => executePromiseTool(tool, input, context),
                      }),
                    update: (id, update) =>
                      editor.update(id, (tool) => {
                        const original = tool.execute
                        const wrapped = promiseExecutor(original)
                        const value: Info = {
                          ...tool,
                          execute: wrapped,
                        }
                        update(value)
                        Object.assign(tool, value, {
                          output: value.output,
                          freeform: value.freeform,
                          options: value.options,
                          execute:
                            value.execute === wrapped
                              ? original
                              : (input: Parameters<Info["execute"]>[0], context: Tool.Context) =>
                                  executePromiseTool(value, input, context),
                        })
                      }),
                    remove: editor.remove,
