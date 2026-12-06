// ── excerpt · packages/core/src/integration.ts lines 706–709 · upstream v2.4.5 891bb1b ──
      list: Effect.fn("Integration.list")(function* () {
        const saved = Map.groupBy(yield* credentials.all(), (credential) => credential.integrationID)
        return sortedEntries().map((entry) => project(entry, resolveConnections(entry, saved.get(entry.ref.id) ?? [])))
      }),
