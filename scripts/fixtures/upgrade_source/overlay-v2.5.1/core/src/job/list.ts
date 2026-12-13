// ── excerpt · packages/core/src/job/list.ts lines 126–128 · upstream v2.5.1 d98c6c1 ──
      const status = sameGeneration ? live.info.status : row.status
      const completed = sameGeneration
        ? live.info.completed_at
