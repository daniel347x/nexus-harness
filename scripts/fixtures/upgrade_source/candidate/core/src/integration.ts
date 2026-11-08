// ── excerpt · packages/core/src/integration.ts lines 690–693 · upstream v2.2.6 dc2ffcf ──
      list: Effect.fn("Integration.list")(function* () {
        const saved = Map.groupBy(yield* credentials.all(), (credential) => credential.integrationID)
        return sortedEntries().map((entry) => project(entry, resolveConnections(entry, saved.get(entry.ref.id) ?? [])))
      }),
