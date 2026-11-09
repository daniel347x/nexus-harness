// ── excerpt · packages/core/src/job.ts lines 267–267 · upstream v2.2.6 dc2ffcf ──
        if (status !== "cancelled") yield* persistBackground(next)
