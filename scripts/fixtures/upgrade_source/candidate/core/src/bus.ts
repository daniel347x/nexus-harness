// ── excerpt · packages/core/src/bus.ts lines 510–536 · upstream v2.2.6 dc2ffcf ──
        const makePayload = (definition: Event.Definition, data: unknown, options: PublishOptions | undefined) =>
          Effect.gen(function* () {
            const serviceLocation = Option.getOrUndefined(yield* Effect.serviceOption(Location.Service))
            const location = options?.global
              ? undefined
              : (options?.location ??
                (serviceLocation
                  ? { directory: serviceLocation.directory, workspaceID: serviceLocation.workspaceID }
                  : undefined))
            return {
              id: options?.id ?? Event.ID.create(),
              created: yield* Clock.currentTimeMillis,
              ...(options?.metadata ? { metadata: options.metadata } : {}),
              type: definition.type,
              ...(location ? { location } : {}),
              data,
            } as Event.Payload
          })

        function publish<D extends Event.Definition>(definition: D, data: Event.Data<D>, options?: PublishOptions) {
          return Effect.gen(function* () {
            const event = (yield* makePayload(definition, data, options)) as Event.Payload<D>
            return yield* publishEvent(definition, event, options?.commit)
          })
        }

        function publishAll<const I extends readonly [PublishInput, ...PublishInput[]]>(events: I) {
