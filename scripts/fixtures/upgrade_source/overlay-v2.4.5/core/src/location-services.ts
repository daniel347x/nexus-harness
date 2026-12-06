// ── excerpt · packages/core/src/location-services.ts lines 177–177 · upstream v2.4.5 891bb1b ──
      const cached = Effect.map(RcMap.keys(inner.rcMap), (keys) => Array.from(keys))
// ── excerpt · packages/core/src/location-services.ts lines 249–249 · upstream v2.4.5 891bb1b ──
        keys: Effect.map(cached, (keys) => Array.from(MutableHashSet.fromIterable(keys.map((key) => key.ref)))),
