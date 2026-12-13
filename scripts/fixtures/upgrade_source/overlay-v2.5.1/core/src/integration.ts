// ── excerpt · packages/core/src/integration.ts lines 769–781 · upstream v2.5.1 d98c6c1 ──
      list: Effect.fn("Integration.list")(function* () {
        const saved = Map.groupBy(yield* credentials.all(), (credential) => credential.integrationID)
        return sortedEntries().map((entry) =>
          project(
            entry,
            resolveConnections(
              entry,
              saved.get(entry.ref.id) ?? [],
              sharedSignIns(entry).map((identity) => ({ identity, saved: saved.get(identity.integrationID) ?? [] })),
            ),
          ),
        )
      }),
