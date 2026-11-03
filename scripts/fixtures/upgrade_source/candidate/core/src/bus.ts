// Verbatim excerpt · upstream v2.0.24 e7a34f09 · core/src/bus.ts
        function publish<D extends Event.Definition>(definition: D, data: Event.Data<D>, options?: PublishOptions) {
          return Effect.gen(function* () {
            const serviceLocation = Option.getOrUndefined(yield* Effect.serviceOption(Location.Service))
            const location = options?.global
              ? undefined
              : (options?.location ??
                (serviceLocation
                  ? { directory: serviceLocation.directory, workspaceID: serviceLocation.workspaceID }
                  : undefined))
            return yield* publishEvent(
              definition,
              {
                id: options?.id ?? Event.ID.create(),
                created: yield* Clock.currentTimeMillis,
                ...(options?.metadata ? { metadata: options.metadata } : {}),
                type: definition.type,
                ...(location ? { location } : {}),
                data,
              } as Event.Payload<D>,
              options?.commit,
            )
          })
        }

        function publishAll<
