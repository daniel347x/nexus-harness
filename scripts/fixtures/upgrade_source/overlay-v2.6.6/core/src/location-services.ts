// ── excerpt · packages/core/src/location-services.ts lines 182–182 · upstream v2.6.6 bd15a6c ──
      const cached = Effect.map(RcMap.keys(inner.rcMap), (keys) => Array.from(keys))
// ── excerpt · packages/core/src/location-services.ts lines 254–254 · upstream v2.6.6 bd15a6c ──
        keys: Effect.map(cached, (keys) => Array.from(MutableHashSet.fromIterable(keys.map((key) => key.ref)))),
