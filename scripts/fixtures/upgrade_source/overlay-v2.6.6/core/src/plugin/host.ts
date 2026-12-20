// ── excerpt · packages/core/src/plugin/host.ts lines 56–57 · upstream v2.6.6 bd15a6c ──
const isPublicEvent = (event: Event.Payload): event is EventManifest.ServerEvent | RpcEvent =>
  EventManifest.isServer(event) || isRpcEvent(event)
// ── excerpt · packages/core/src/plugin/host.ts lines 707–725 · upstream v2.6.6 bd15a6c ──
    event: {
      // The bus only delivers the requested types, which TypeScript cannot follow through the generic signature.
      subscribe: ((input?: { readonly types?: ReadonlyArray<string> }) => {
        if (!input?.types?.length) return bus.subscribe().pipe(Stream.filter(isPublicEvent))
        const unknown = new Array<string>()
        const [first, ...rest] = input.types.flatMap((type) => {
          if (isRpcType(type)) return [Rpc.eventDefinition(type)]
          const definition = EventManifest.Server.get(type)
          if (!definition) unknown.push(type)
          return definition ? [definition] : []
        })
        const events = first ? bus.subscribe([first, ...rest]) : Stream.never
        if (unknown.length === 0) return events
        return Stream.unwrap(
          Effect.logWarning("ignoring unknown event types", { pluginID, types: unknown }).pipe(Effect.as(events)),
        )
      }) as Plugin.Context["event"]["subscribe"],
    },
    storage: storage(kv, pluginID),
