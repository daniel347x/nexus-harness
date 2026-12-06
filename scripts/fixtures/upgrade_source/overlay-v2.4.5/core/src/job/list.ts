// ── excerpt · packages/core/src/job/list.ts lines 126–128 · upstream v2.4.5 891bb1b ──
      const status = sameGeneration ? live.info.status : row.status
      const completed = sameGeneration
        ? live.info.completed_at
