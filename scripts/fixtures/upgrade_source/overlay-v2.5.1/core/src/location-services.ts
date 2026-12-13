// ── excerpt · packages/core/src/location-services.ts lines 182–182 · upstream v2.5.1 d98c6c1 ──
      const cached = Effect.map(RcMap.keys(inner.rcMap), (keys) => Array.from(keys))
// ── excerpt · packages/core/src/location-services.ts lines 254–254 · upstream v2.5.1 d98c6c1 ──
        keys: Effect.map(cached, (keys) => Array.from(MutableHashSet.fromIterable(keys.map((key) => key.ref)))),
